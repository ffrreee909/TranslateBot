import hashlib
import json
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import quote
import wave

import httpx
import lameenc
from piper_tts import PiperVoice, SynthesisConfig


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
                model = download_voice(language, self.directory)
                self.voice = None
                self.language = None
                self.voice = PiperVoice.load(model)
                self.language = language
            return self.encode_voice(text)

    def encode_voice(self, text: str) -> bytes:
        audio = BytesIO()
        with wave.open(audio, "wb") as wav:
            self.voice.synthesize_wav(
                text, wav, syn_config=SynthesisConfig(length_scale=1.05, sentence_silence=0.25),
            )
        audio.seek(0)
        encoded = BytesIO()
        with wave.open(audio, "rb") as wav:
            encoder = lameenc.Encoder()
            encoder.set_bit_rate(48)
            encoder.set_in_sample_rate(wav.getframerate())
            encoder.set_channels(wav.getnchannels())
            encoder.set_quality(3)
            while data := wav.readframes(16_384):
                encoded.write(encoder.encode(data))
            encoded.write(encoder.flush())
        return encoded.getvalue()
