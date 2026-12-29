import asyncio
import json
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from telegram import CallbackQuery, Update

import bot


def make_message(chat_id, **fields):
    return SimpleNamespace(
        chat_id=chat_id,
        text=fields.get("text"),
        document=fields.get("document"),
        photo=fields.get("photo", []),
        reply_text=AsyncMock(),
        reply_document=AsyncMock(),
        reply_voice=AsyncMock(),
    )


class LimitTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        def respond(request):
            body = json.loads(request.content)
            instruction = body["messages"][0]["content"]
            output = "English" if instruction.startswith("Identify the language") else "Guten Morgen!"
            return httpx.Response(200, json={"done": True, "message": {"content": output}})

        self.client = httpx.AsyncClient(
            base_url="http://127.0.0.1:11434",
            transport=httpx.MockTransport(respond),
        )
        self.worker = bot.TranslateBot(self.client, "test")
        self.context = SimpleNamespace(user_data={}, application=SimpleNamespace(
            create_task=lambda coro, **kwargs: asyncio.create_task(coro),
        ))

    async def asyncTearDown(self):
        active = list(self.worker.jobs.values())
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        await self.client.aclose()

    def test_chat_rate_is_bounded_and_recovers(self):
        with patch.object(bot, "monotonic", return_value=100):
            for _ in range(bot.CHAT_REQUESTS_PER_MINUTE):
                self.assertEqual(self.worker.admit(1), (True, False))
            self.assertEqual(self.worker.admit(1), (False, True))
            self.assertEqual(self.worker.admit(1), (False, False))
        with patch.object(bot, "monotonic", return_value=161):
            self.assertEqual(self.worker.admit(1), (True, False))
            for chat in range(2, bot.MAX_TRACKED_CHATS + 2):
                self.worker.admit(chat)
            self.assertLessEqual(len(self.worker.chat_windows), bot.MAX_TRACKED_CHATS)

    async def test_queue_limits_and_cancellation(self):
        started = []
        release = asyncio.Event()

        async def process(chat_id):
            started.append(chat_id)
            await release.wait()

        for chat in range(1, bot.MAX_TOTAL_JOBS + 1):
            await self.worker.queue_job(make_message(chat), None, self.context, process, chat)
        await asyncio.sleep(0)
        self.assertEqual(started, [1, 2])

        overflow = make_message(100, text="Another text")
        await self.worker.receive(SimpleNamespace(effective_message=overflow, effective_chat=SimpleNamespace(id=100)), self.context)
        self.assertIn("очередь заполнена", overflow.reply_text.await_args.args[0].lower())
        self.assertNotIn(100, self.worker.jobs)

        queued = self.worker.jobs[3]
        queued.cancel()
        await asyncio.gather(queued, return_exceptions=True)
        self.assertNotIn(3, self.worker.jobs)
        release.set()
        await asyncio.gather(*list(self.worker.jobs.values()))
        self.assertEqual(started, [1, 2, 4, 5, 6, 7, 8])
        self.assertEqual(self.worker.jobs, {})

    def test_pending_text_is_bounded_and_expires(self):
        with patch.object(bot, "monotonic", return_value=100):
            self.worker.pending[1] = bot.Pending("x" * bot.MAX_PENDING_TEXT, True, 200)
            self.assertFalse(self.worker.pending_has_room(2, 1))
            self.assertTrue(self.worker.pending_has_room(1, 1))
        with patch.object(bot, "monotonic", return_value=201):
            self.worker.expire_pending()
            self.assertTrue(self.worker.pending_has_room(2, 1))

    async def test_cancelled_thread_finishes_before_slot_is_released(self):
        entered = threading.Event()
        release = threading.Event()

        def blocking():
            entered.set()
            release.wait(timeout=5)

        task = asyncio.create_task(bot.finish_blocking_call(blocking))
        await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0.02)
        self.assertFalse(task.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task

    async def test_normal_translation_and_voice_callback_still_work(self):
        source = make_message(10, text="Good morning!")
        await self.worker.receive(SimpleNamespace(effective_message=source, effective_chat=SimpleNamespace(id=10)), self.context)
        await self.worker.jobs[10]
        self.assertIn(10, self.worker.pending)
        answer = make_message(10, text="немецкий")
        await self.worker.receive(SimpleNamespace(effective_message=answer, effective_chat=SimpleNamespace(id=10)), self.context)
        await self.worker.jobs[10]
        self.assertEqual(answer.reply_text.await_args.args[0], "Guten Morgen!")
        button = answer.reply_text.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertEqual(button.callback_data, "listen:de")

        application = bot.build_application("123456:placeholder", self.client, "test")
        update = Update.de_json({
            "update_id": 1,
            "callback_query": {
                "id": "3", "chat_instance": "one", "data": "listen:de",
                "from": {"id": 10, "is_bot": False, "first_name": "Test"},
                "message": {"message_id": 11, "date": 1700000000,
                            "chat": {"id": 10, "type": "private"}, "text": "Guten Morgen!"},
            },
        }, application.bot)
        self.worker.speak_translation = AsyncMock()
        with patch.object(CallbackQuery, "answer", new_callable=AsyncMock):
            await self.worker.listen(update, self.context)
            await self.worker.jobs[10]
        self.worker.speak_translation.assert_awaited_once_with(update.callback_query.message, "de")


    async def test_stop_pauses_translation_and_cancels_job(self):
        mention = make_message(55, text=bot.STOP_BUTTON)
        update = SimpleNamespace(effective_message=mention, effective_chat=SimpleNamespace(id=55))
        async def slow():
            await asyncio.sleep(10)
        await self.worker.queue_job(mention, update, self.context, slow)
        task = self.worker.jobs[55]
        with patch.dict(os.environ, {'STATS_OWNER_ID': '55'}):
            await self.worker.stop(update, self.context)
        await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(self.context.user_data['paused'])
        self.assertNotIn(55, self.worker.jobs)
        await self.worker.receive(update, self.context)
        self.assertNotIn(55, self.worker.jobs)
        mention.text = bot.START_BUTTON
        await self.worker.start(update, self.context)
        self.assertFalse(self.context.user_data['paused'])

    async def test_owner_controls_hidden_for_other_users(self):
        from telegram import ReplyKeyboardMarkup, ReplyKeyboardRemove
        from user_stats import owner_keyboard, STATS_BUTTON
        with patch.dict(os.environ, {'STATS_OWNER_ID': '55'}):
            self.assertIsInstance(owner_keyboard(56, bot.CONTROL_KEYBOARD), ReplyKeyboardRemove)
            owner_menu = owner_keyboard(55, bot.CONTROL_KEYBOARD)
            self.assertEqual(owner_menu.keyboard[-1][0].text, STATS_BUTTON)
            language_menu = ReplyKeyboardMarkup(bot.LANGUAGE_CHOICES + [[bot.START_BUTTON, bot.STOP_BUTTON]])
            public_menu = owner_keyboard(56, language_menu)
            self.assertEqual([[button.text for button in row] for row in public_menu.keyboard], bot.LANGUAGE_CHOICES)
            message = make_message(56, text=bot.STOP_BUTTON)
            update = SimpleNamespace(effective_message=message, effective_chat=SimpleNamespace(id=56))
            await self.worker.stop(update, self.context)
            self.assertFalse(self.context.user_data.get('paused', False))

    async def test_image_dialogue_preserves_formatting(self):
        original = r"[Speaker 1] Hello\n\n[Speaker 2] Hi\n\n[Speaker 3] Welcome"
        translation = r"[Speaker 1] Hello\n\n[Speaker 2] Hi\n\n[Speaker 3] Welcome"
        self.worker.ask = AsyncMock(side_effect=[original, json.dumps(["[Speaker 1]", "[Speaker 2]", "[Speaker 3]"]), translation])
        source = await self.worker.read_image(b"image")
        self.assertEqual(source.split("\n\n"), [
            "[Speaker 1] Hello", "[Speaker 2] Hi", "[Speaker 3] Welcome",
        ])
        message = make_message(50)
        await self.worker.translate(message, bot.Pending(source, False, 200, image_source=True), "English")
        self.assertEqual(message.reply_text.await_args.args[0], source)
        self.assertIn("same sequence", self.worker.ask.await_args.args[0])

    def test_image_dialogue_removes_json_envelope(self):
        turns = ["[Speaker 1] Hello", "[Speaker 2] Hi"]
        self.assertEqual(bot.normalize_image_line_breaks(json.dumps(turns)), "\n\n".join(turns))
        self.assertEqual(bot.normalize_image_line_breaks(turns[0] + '"]'), turns[0])

    async def test_image_dialogue_review_keeps_same_character(self):
        source = "[Speaker 1] Hello\n\n[Speaker 2] I'm speaking again"
        self.worker.ask = AsyncMock(side_effect=[source, json.dumps(["[Speaker 1]", "[Speaker 1]"])])
        self.assertEqual(await self.worker.read_image(b"image"),
                         "[Speaker 1] Hello\n\n[Speaker 1] I'm speaking again")

    async def test_image_dialogue_retries_changed_speaker_order(self):
        source = "[Speaker 1] Hello\n\n[Speaker 2] Hi\n\n[Speaker 1] Goodbye"
        wrong_order = "[Speaker 2] Hi\n\n[Speaker 1] Hello"
        self.worker.ask = AsyncMock(side_effect=[wrong_order, source])
        message = make_message(50)
        await self.worker.translate(message, bot.Pending(source, False, 200, image_source=True), "English")
        self.assertEqual(message.reply_text.await_args.args[0], source)
        self.assertEqual(self.worker.ask.await_count, 2)

    async def test_album_preserves_photo_order_and_empty_photo(self):
        self.worker.read_image = AsyncMock(side_effect=lambda data: data.decode())
        self.worker.ask = AsyncMock(side_effect=lambda instruction, text: (
            "English" if instruction.startswith("Identify the language") else f"Translated {text}"
        ))
        for message_id, contents in [(13, b"third"), (11, b"first"), (12, b""),
                                     (15, b"fifth"), (14, b"fourth")]:
            file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=contents))
            photo = SimpleNamespace(file_size=len(contents), get_file=AsyncMock(return_value=file))
            source = make_message(50, photo=[photo])
            source.media_group_id = "album1"
            source.message_id = message_id
            await self.worker.receive(SimpleNamespace(effective_message=source, effective_chat=SimpleNamespace(id=50)), self.context)
        with patch.object(bot, "ALBUM_IDLE_SECONDS", 0):
            await self.worker.jobs[50]
        self.assertEqual(self.worker.pending[50].photos, ["first", "", "third", "fourth", "fifth"])
        self.assertNotIn(50, self.worker.albums)
        answer = make_message(50, text="русский")
        await self.worker.receive(SimpleNamespace(effective_message=answer, effective_chat=SimpleNamespace(id=50)), self.context)
        await self.worker.jobs[50]
        result = answer.reply_text.await_args.args[0]
        self.assertEqual(result, "Фото 1\nTranslated first\n\nФото 2\nТекст не распознан.\n\nФото 3\nTranslated third\n\nФото 4\nTranslated fourth\n\nФото 5\nTranslated fifth")
        self.assertNotIn(50, self.worker.pending)

    async def test_album_rejects_more_than_five_photos(self):
        first = None
        for message_id in range(6):
            source = make_message(51, photo=[SimpleNamespace()])
            source.media_group_id = "album2"
            source.message_id = message_id
            first = first or source
            await self.worker.receive(SimpleNamespace(effective_message=source, effective_chat=SimpleNamespace(id=51)), self.context)
        with patch.object(bot, "ALBUM_IDLE_SECONDS", 0):
            await self.worker.jobs[51]
        self.assertIn("5 фотографий", first.reply_text.await_args.args[0])
        self.assertNotIn(51, self.worker.pending)
        self.assertNotIn(51, self.worker.albums)


if __name__ == "__main__":
    unittest.main()
