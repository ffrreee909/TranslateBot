import hashlib
import json
import re
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import quote
import wave

import httpx
import lameenc


CATALOG = json.loads(Path(__file__).with_name("voice-models.json").read_text(encoding="utf-8"))
VOICE_REPOSITORY = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/"
    "890beba2eedb4aa016bdea94cd4f8b0b47dfd359/"
)


def valid_file(path: Path, info: dict) -> bool:
    if not path.is_file() or path.stat().st_size != info["size_bytes"]:
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, "md5").hexdigest() == info["md5_digest"]


def download_voice(language: str, directory: Path) -> Path:
    entry = CATALOG[language]
    folder = directory / entry["name"]
    folder.mkdir(parents=True, exist_ok=True)

    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(90, connect=20)) as client:
        for remote_path, info in entry["files"].items():
            local = folder / Path(remote_path).name
            if valid_file(local, info):
                continue
            with NamedTemporaryFile(dir=folder, delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    with client.stream("GET", VOICE_REPOSITORY + quote(remote_path)) as response:
                        response.raise_for_status()
                        size = 0
                        for data in response.iter_bytes():
                            size += len(data)
                            if size > info["size_bytes"]:
                                raise ValueError("Voice file exceeds expected size")
                            stream.write(data)
                    stream.close()
                    if not valid_file(temporary, info):
                        raise ValueError("Voice file failed verification")
                    temporary.replace(local)
                finally:
                    stream.close()
                    temporary.unlink(missing_ok=True)

    return folder / (entry["name"] + ".onnx")


class VoiceEngine:
    def __init__(self, directory: Path):
        self.directory = directory
        self.lock = Lock()
        self.voice = None
        self.language = None

    def speak(self, text: str, language: str) -> bytes:
        with self.lock:
            if self.language != language:
                from piper_tts import PiperVoice

                model = download_voice(language, self.directory)
                self.voice = None
                self.language = None
                self.voice = PiperVoice.load(model)
                self.language = language
            return self.encode_voice(text, language)

    def encode_voice(self, text: str, language: str) -> bytes:
        from piper_tts import SynthesisConfig

        if language == "ru":
            for term, pronunciation in (
                ("BIOS", "биос"), ("UEFI", "ю-эф-ай"), ("NVMe", "эн-ви-эм-и"),
                ("SSD", "эс-эс-ди"), ("SATA", "сата"),
            ):
                text = re.sub(rf"(?<!\w){re.escape(term)}(?!\w)", pronunciation, text, flags=re.I)
        encoder = None
        result = BytesIO()
        for phrase, pause in speech_phrases(text):
            config = SynthesisConfig(length_scale=1.20, sentence_silence=0.40)
            sample_rate = None
            for chunk in self.voice.synthesize(phrase, syn_config=config):
                if encoder is None:
                    encoder = mp3_encoder(chunk.sample_rate, chunk.sample_channels)
                sample_rate = chunk.sample_rate
                result.write(encoder.encode(chunk.audio_int16_bytes))
            if sample_rate and pause:
                result.write(encoder.encode(b"\x00\x00" * int(sample_rate * pause)))
        if encoder is None:
            raise ValueError("No speech generated")
        result.write(encoder.flush())
        return result.getvalue()


def speech_phrases(text: str):
    """Keep punctuation and add pauses at clause and list boundaries."""
    start = 0
    for boundary in re.finditer(r"[,;:]\s+|[.!?。！？]\s+|\n+", text):
        phrase = text[start:boundary.end()].strip()
        if phrase:
            pause = 0.22 if boundary.group()[0] in ",;:" and "\n" not in boundary.group() else 0.42
            yield phrase, pause
        start = boundary.end()
    if text[start:].strip():
        yield text[start:].strip(), 0


def mp3_encoder(sample_rate: int, channels: int = 1):
    encoder = lameenc.Encoder()
    encoder.set_bit_rate(48)
    encoder.set_in_sample_rate(sample_rate)
    encoder.set_channels(channels)
    encoder.set_quality(3)
    return encoder


def encode_wave(audio: bytes) -> bytes:
    result = BytesIO()
    with wave.open(BytesIO(audio), "rb") as wav:
        if wav.getsampwidth() != 2:
            raise ValueError("Unsupported PCM sample width")
        encoder = mp3_encoder(wav.getframerate(), wav.getnchannels())
        while data := wav.readframes(16_384):
            result.write(encoder.encode(data))
        result.write(encoder.flush())
    return result.getvalue()
