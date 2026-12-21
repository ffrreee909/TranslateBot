import base64

import httpx

from speech import encode_wave


class FreeQuotaExceeded(ValueError):
    pass


class GeminiBackend:
    def __init__(self, client: httpx.AsyncClient, model: str, speech_model: str):
        self.client = client
        self.model = model
        self.speech_model = speech_model

    async def interaction(self, body: dict) -> dict:
        response = await self.client.post("/v1beta/interactions", json={**body, "store": False})
        if response.status_code == 429:
            raise FreeQuotaExceeded("Gemini free quota reached")
        response.raise_for_status()
        result = response.json()
        if result.get("status") not in (None, "completed"):
            raise ValueError("Incomplete Gemini response")
        return result

    @staticmethod
    def output_parts(result: dict, kind: str) -> list[dict]:
        return [
            content
            for step in result.get("steps", [])
            if step.get("type") == "model_output"
            for content in step.get("content", [])
            if content.get("type") == kind
        ]

    async def ask(self, instruction: str, text: str, image: str | None = None) -> str:
        content = [{"type": "text", "text": text}]
        if image is not None:
            content.append({"type": "image", "mime_type": "image/jpeg", "data": image})
        result = await self.interaction({
            "model": self.model,
            "system_instruction": instruction,
            "input": content,
            "generation_config": {"max_output_tokens": 8000, "thinking_level": "minimal"},
        })
        return "\n".join(part.get("text", "") for part in self.output_parts(result, "text")).strip()

    async def speak(self, text: str, language: str) -> bytes:
        result = await self.interaction({
            "model": self.speech_model,
            "input": [{
                "type": "user_input",
                "content": [{
                    "type": "text",
                    "text": text,
                    "annotations": [{
                        "type": "speech_metadata",
                        "style": (
                            "Read the exact supplied text. Calm, clear pronunciation for language learning, "
                            "slightly slower than normal conversation; make short pauses at commas and "
                            "longer pauses at sentence endings and list items. Use the text's own language."
                        ),
                    }],
                }],
            }],
            "response_format": {"type": "audio", "mime_type": "audio/wav"},
            "generation_config": {"speech_config": [{"voice": "Kore"}]},
        })
        parts = self.output_parts(result, "audio")
        if not parts or not parts[-1].get("data"):
            raise ValueError("Gemini returned no audio")
        data = base64.b64decode(parts[-1]["data"], validate=True)
        return encode_wave(data)
