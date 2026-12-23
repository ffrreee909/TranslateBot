# TranslateBot

An open-source multilingual Telegram bot for translation and language learning, using local Ollama and Piper models.

- Translate text messages, photos, TXT, PDF, and DOCX files.
- Send up to five photos in one Telegram album, choose a language once and receive numbered translations in the original photo order.
- Translate readable text from public webpages by sending an HTTP or HTTPS link. Pages behind a login or requiring JavaScript may be unavailable; send their text or screenshot instead.
- Extract text from images, scanned PDF pages, and embedded Word images.
- Choose a target language and receive a written translation. Longer translations are delivered as a TXT file.
- Listen to translations through a button that generates playable voice messages in Telegram. Voice models are available for 20 languages.
- Review longer translations against the source to improve terminology, completeness, and numeric accuracy.

The bot can serve multiple private Telegram chats. In its default configuration, translation and speech run on the server that hosts the bot, using Qwen 3.5 4B and Piper. Translation and voice quality vary by language. Files are limited to 20 MB and 500,000 characters of extracted text. Large files can take substantial time on CPU-only hardware.

## Resource and abuse controls

Each private chat may have one running or queued operation and up to 12 incoming requests per minute. The bot runs two jobs concurrently, with a total capacity of eight running and queued jobs. PDF documents may contain up to 1,000 pages, with up to 100 scanned pages or embedded DOCX images requiring OCR per document. A separate outgoing Telegram rate limiter reduces flooding. The bot uses outbound long polling and does not expose a public web listener. On a VPS, use SSH public-key authentication and restrict administrative access.

## Local setup

Install Python 3.11 or newer and [Ollama](https://docs.ollama.com/). Start Ollama, then pull the translation model:

```bash
ollama pull qwen3.5:4b
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
read -r -s -p 'Telegram BotFather token: ' TELEGRAM_BOT_TOKEN
echo
export TELEGRAM_BOT_TOKEN
.venv/bin/python bot.py
```

On Windows, see the [Russian setup guide](README.md) for PowerShell instructions. Get a Telegram bot token from BotFather and enter it locally.

## Ubuntu server

The included installer prepares a Linux service for automatic startup. Ubuntu Server 24.04, 8–12 GB of RAM, and at least 20 GB of free storage are a reasonable starting configuration for CPU inference. A faster processor improves large-document throughput.

```bash
sudo bash server-setup.sh prepare
# Stop any other running instance of the same Telegram bot before activation.
sudo bash server-setup.sh activate
```

Install the systemd service using a bot token entered through the hidden prompt. Ollama is bound to the loopback interface. Voice models are downloaded when a supported language is first requested and cached locally. The service uses no paid external inference API by default.

## Models and license

TranslateBot is licensed under GPL-3.0. Model weights and external libraries are distributed separately under their own licenses.

- [Qwen 3.5 4B in Ollama](https://ollama.com/library/qwen3.5:4b)
- [Piper text-to-speech](https://github.com/OHF-Voice/piper1-gpl)
- [Piper voice catalog and individual model cards](https://huggingface.co/rhasspy/piper-voices)
- [Telegram Bot API](https://core.telegram.org/bots/api)

## Optional cloud deployment

The included Render Blueprint supports a lightweight Gemini backend for translation, OCR, and speech synthesis. Set the Telegram token and a Gemini API key as service secrets. This processing is performed by Google and is subject to Gemini's free-tier quotas. A free Render web service can spin down when idle and may take time to wake. Stop any local instance using the same Telegram token before switching the webhook.
