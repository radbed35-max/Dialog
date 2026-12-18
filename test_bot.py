"""Offline integration tests. No connection to Telegram or real user data."""
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import asyncio
from aiogram.types import File
from pathlib import Path
import time
import FantBot as b


class Checks(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        prev = b.HOME, b.DB_PATH, b.cipher
        def restore():
            b.HOME, b.DB_PATH, b.cipher = prev
        self.addCleanup(restore)
        b.HOME = Path(tmp.name)
        b.DB_PATH = str(b.HOME / "test.db")
        b.prepare_storage()
        await b.init_db()
        self.bot = AsyncMock()
        self.now = int(time.time())
        for uid in (10, 20):
            await b.save_connection(self.bc(uid))
            await b.add_subscription(uid, b.TRIAL_DURATION)

    def bc(self, uid, enabled=True):
        return b.BusinessConnection(id=str(uid), user=dict(id=uid, first_name="Owner", is_bot=False),
                                    user_chat_id=uid, date=self.now, is_enabled=enabled)

    def msg(self, text="Первый", uid=10, sender=3, **kwargs):
        return b.Message.model_validate(dict(message_id=55, date=self.now, business_connection_id=str(uid),
            chat=dict(id=3, type="private"), from_user=dict(id=sender, first_name="<A>", is_bot=False),
            text=text, **kwargs))

    async def delete(self, uid=10):
        await b.deletion(b.BusinessMessagesDeleted(business_connection_id=str(uid),
                         chat=self.msg().chat, message_ids=[55,55]), self.bot)

    async def drain(self):
        for _ in range(20):
            if not await b.deliver(self.bot):
                return
        self.fail("queue stuck")

    async def counts(self):
        async with b.storage() as db:
            return tuple(await b.one(db, "SELECT (SELECT COUNT(*) FROM archive),(SELECT COUNT(*) FROM queue)"))

    async def test_history(self):
        await b.on_business_message(self.msg(), self.bot)
        await b.on_business_message(self.msg("Чужое", uid=20), self.bot)
        for text in ["Второй","Второй","Третий"]:
            await b.modification(self.msg(text), self.bot)
        await self.delete()
        await self.delete()
        b.prepare_storage()
        await self.drain()
        calls = self.bot.send_message.await_args_list
        self.assertEqual([x.kwargs["chat_id"] for x in calls], [10]*3)
        self.assertIn("Было\nПервый\n\nСтало\nВторой", calls[0].kwargs["text"])
        self.assertIn("Было\nВторой\n\nСтало\nТретий", calls[1].kwargs["text"])
        self.assertIn("Третий", calls[2].kwargs["text"])
        self.assertNotIn("Третий".encode(), Path(b.DB_PATH).read_bytes())

    async def test_expiry(self):
        self.now -= 86300
        await b.on_business_message(self.msg(), self.bot)
        await b.modification(self.msg("Правка"), self.bot)
        async with b.storage() as db:
            self.assertEqual((await b.one(db, "SELECT deadline FROM archive"))[0], self.now+86400)
            await db.execute("UPDATE archive SET deadline=0")
        await self.drain()
        self.bot.send_message.assert_not_called()
        await b.prune()
        self.assertEqual(await self.counts(), (0,0))
        self.now -= 200
        await b.modification(self.msg("Опоздало"), self.bot)
        self.assertEqual(await self.counts(), (0,0))


    async def test_access(self):
        await b.on_business_message(self.msg(sender=10), self.bot)
        await b.on_business_message(self.msg(has_protected_content=True), self.bot)
        await b.remove_subscription(10)
        await b.on_business_message(self.msg(), self.bot)
        await b.ban_user(20, "test", 100)
        await b.on_business_message(self.msg(uid=20), self.bot)
        self.assertEqual(await self.counts(), (0,0))

    async def test_disconnect(self):
        await b.on_business_message(self.msg(), self.bot)
        await self.delete()
        await b.connection(self.bc(10,False),self.bot)
        self.assertEqual(await self.counts(), (0,0))

    async def test_payment(self):
        p = SimpleNamespace(telegram_payment_charge_id="charge", currency="XTR", total_amount=50, invoice_payload="sub_1_10")
        self.assertEqual(b.valid_plan(10,p),"1")
        self.assertIsNone(b.valid_plan(20,p))
        self.assertIsNotNone(await b.add_subscription(10,b.TRIAL_DURATION,p))
        self.assertIsNone(await b.add_subscription(10,b.TRIAL_DURATION,p))
        p.total_amount=1
        self.assertIsNone(b.valid_plan(10,p))

    async def test_retry(self):
        await b.on_business_message(self.msg("😎"*4000), self.bot)
        await self.delete()
        self.bot.send_message.side_effect = TimeoutError
        await b.deliver(self.bot)
        self.assertEqual(await self.counts(), (1,3))
        async with b.storage() as db:
            await db.execute("UPDATE queue SET due=0")
        self.bot.send_message.side_effect = None
        await self.drain()
        self.assertEqual(await self.counts(), (1,0))

    async def test_menu(self):
        m = AsyncMock()
        m.from_user.id=31
        m.from_user.username="demo"
        m.from_user.full_name="Demo"
        m.text="/start"
        await b.cmd_start(m,self.bot)
        self.assertTrue(await b.has_active_subscription(31))
        await b.settings(m)
        await b.diagnostics(m,self.bot)
        self.assertIn("tg-emoji",m.answer.await_args.args[0])



    async def test_settings(self):
        cb = AsyncMock()
        cb.message.chat.id = cb.from_user.id = 10
        cb.data = "opt:edits"
        await b.toggle(cb)
        await b.on_business_message(self.msg(), self.bot)
        await b.modification(self.msg("Изменено"), self.bot)
        self.assertEqual(await self.counts(), (1,0))
        await self.delete()
        self.assertEqual(await self.counts(), (1,1))
        cb.data = "opt:enabled"
        await b.toggle(cb)
        await b.on_business_message(self.msg(), self.bot)
        self.assertEqual(await self.counts(), (0,0))

    async def test_subscription_revoked_before_delivery(self):
        await b.on_business_message(self.msg(), self.bot)
        await self.delete()
        await b.remove_subscription(10)
        await self.drain()
        self.bot.send_message.assert_not_called()

    async def test_emoji(self):
        m = AsyncMock()
        m.from_user.id = b.ADMIN_ID
        m.entities = [SimpleNamespace(custom_emoji_id="999")]
        self.bot.get_custom_emoji_stickers.return_value = [SimpleNamespace(is_animated=True,emoji="🔥")]
        await b.choose_emoji(m, self.bot)
        self.assertIn('emoji-id="999"', m.answer.await_args.args[0])



    async def test_layout(self):
        m = self.msg("Первый")
        m = m.model_copy(update={"from_user":m.from_user.model_copy(update={"username":"test_author"})})
        await b.on_business_message(m, self.bot)
        await self.delete()
        await self.drain()
        body = self.bot.send_message.await_args.kwargs["text"]
        self.assertIn("Автор: <A>\nПерсонаж: @test_author\nВремя: ",body)
        self.assertTrue(body.endswith("МСК\n\nПервый"))
        self.assertIn("без username", b.notice_header({"author":"Old"}, m.date))


    async def test_renew(self):
        start = await b.add_subscription(10, b.timedelta(days=2))
        payment = SimpleNamespace(telegram_payment_charge_id="new_charge", total_amount=50)
        new = await b.add_subscription(10,b.timedelta(days=30),payment)
        self.assertEqual(new-start, b.timedelta(days=30))
        m=AsyncMock()
        m.from_user.id=10
        m.from_user.username="demo"
        m.from_user.full_name="Demo"
        await b.cmd_subscribe(m)
        self.assertIn("Продлить подписку",m.answer.await_args.args[0])

    async def test_button_icons(self):
        self.bot.get_forum_topic_icon_stickers.return_value = [
            SimpleNamespace(custom_emoji_id="999",emoji="🔒",is_animated=True)]
        await b.load_icons(self.bot)
        buttons = [x for row in b.main_reply_keyboard().keyboard for x in row]
        self.assertEqual(buttons[3].model_dump()["icon_custom_emoji_id"], "999")
        self.assertEqual(buttons[3].text, "Защита данных")
        self.assertEqual(buttons[-1].text, "Продлить подписку")
        self.assertEqual(len(buttons),9)
        m = AsyncMock()
        m.from_user.id = b.ADMIN_ID
        m.entities = [SimpleNamespace(custom_emoji_id="777")]
        m.text = "/icons 4 🔒"
        self.bot.get_custom_emoji_stickers.return_value = [SimpleNamespace(is_animated=True,emoji="🔒")]
        await b.configure_icons(m,self.bot)
        self.assertEqual(b.menu_icons[3],"777")
        self.assertIn("🔒",b.main_reply_keyboard(False).keyboard[1][1].text)

    def original(self, kind="photo", **extra):
        obj = dict(file_id="large_id_abcdefgh", file_unique_id="unique", width=10,
                   height=10, length=10, duration=5)
        media_value = [dict(obj, file_id="thumb"), obj] if kind == "photo" else obj
        if kind == "animation":
            extra["document"] = dict(obj, file_id="another")
        return self.msg(None, **{kind: media_value}, **extra)

    def answer(self, original=None):
        msg = self.msg("ответ", sender=10, reply_to_message=original or self.original())
        return msg.model_copy(update={"message_id": 60})

    def remote(self, *, size=4, content=b"data", exc=None):
        self.bot.get_file.return_value = File(file_id="large_id_abcdefgh",
            file_unique_id="unique", file_size=size, file_path="files/test")
        async def download(file, *, destination):
            self.assertEqual(file, self.bot.get_file.return_value.file_path)
            if content is not None:
                Path(destination).write_bytes(content)
            if exc:
                raise exc
        self.bot.download_file.side_effect = download

    async def record(self):
        async with b.storage() as db:
            return await b.one(db, "SELECT * FROM saved_media")

    async def test_real_aiogram_download_flow(self):
        # Реальный Bot.download. Вместо сети — подмена getFile и потока download_file.
        async with b.Bot("123456:offline") as api:
            api.get_file = AsyncMock(return_value=File(file_id="large_id_abcdefgh",
                file_unique_id="unique", file_size=4, file_path="files/test"))
            async def simulated_download(file_path, destination, **kwargs):
                Path(destination).write_bytes(b"data")
            api.download_file = AsyncMock(side_effect=simulated_download)
            api.send_document = AsyncMock()
            api.send_message = AsyncMock()
            await b.on_business_message(self.answer(), api)
            api.get_file.assert_awaited_once()
            api.send_document.assert_awaited_once()
            self.assertEqual(api.send_document.await_args.args[0],10)
            file = api.send_document.await_args.args[1]
            self.assertIsInstance(file, b.FSInputFile)
            self.assertEqual(b"".join([part async for part in file.read(api)]), b"data")

    async def test_media_kinds(self):
        self.remote()
        for n, kind in enumerate(("photo","video","video_note","voice","animation","document")):
            reply = self.original(kind).model_copy(update={"message_id": n + 100})
            self.assertEqual(b._extract_media_from_reply(reply), ("large_id_abcdefgh",kind))
            await b.on_business_message(self.answer(reply), self.bot)
            self.assertTrue(await b.is_media_already_saved(10,3,n + 100))
            self.assertFalse(await b.is_media_already_saved(20,3,n + 100))
            self.assertEqual(self.bot.get_file.await_args.args[0],"large_id_abcdefgh")
            doc = self.bot.send_document.await_args
            self.assertEqual(doc.args[0],10)
            self.assertNotIn("caption",doc.kwargs)
            self.assertEqual(Path(doc.args[1].path).read_bytes(), b"data")
            text = self.bot.send_message.await_args.args[1]
            self.assertIn("👀 Файл сохранён.",text)
            self.assertIn("Тип: "+kind,text)
        self.assertEqual(self.bot.send_document.await_count,6)
        self.assertEqual(b._extract_media_from_reply(self.msg()), (None,None))

    async def test_ignore_unrelated(self):
        p = self.original()
        for msg in (self.msg(reply_to_message=p), self.msg(sender=10),
                    self.answer(p.model_copy(update={"from_user":self.msg(sender=10).from_user})),
                    self.answer(p.model_copy(update={"business_connection_id":"20"})),
                    self.answer(p.model_copy(update={"chat":p.chat.model_copy(update={"id":7})})),
                    self.answer(self.msg("привет")),
                    self.answer(p.model_copy(update={"date":p.date-b.ARCHIVE_TTL}))):
            await b.on_business_message(msg, self.bot)
        self.bot.get_file.assert_not_called()
        self.bot.send_message.assert_not_called()
        self.assertIsNone(await self.record())

    async def test_protected_and_hidden(self):
        await b.on_business_message(self.original(), self.bot)
        for reply in (self.original(has_protected_content=True), self.msg(None)):
            await b.on_business_message(self.answer(reply), self.bot)
            self.assertIn("has_protected_content" if reply.has_protected_content else "Не удалось скачать", self.bot.send_message.await_args.args[1])
        self.bot.get_file.assert_not_called()
        self.bot.send_document.assert_not_called()
        self.assertIsNone(await self.record())

    async def test_broken_download(self):
        for content,exc in ((None,None),(b"",None),(b"ab",None),(b"ab",TimeoutError("timeout"))):
            self.remote(content=content,exc=exc)
            await b.on_business_message(self.answer(),self.bot)
            self.assertIn("Не удалось скачать файл.",self.bot.send_message.await_args.args[1])
            self.assertIsNone(await self.record())
            self.assertEqual(list((b.HOME/"saved_media").iterdir()),[])
        self.bot.send_document.assert_not_called()

    async def test_get_file_failure_redacts_log(self):
        fake = "123456:" + "x"*30
        self.bot.get_file.side_effect = RuntimeError(f"server error /bot{fake}/large_id_abcdefgh")
        with self.assertLogs("FantBot", level="WARNING") as logs:
            await b.on_business_message(self.answer(), self.bot)
        self.assertNotIn(fake,str(logs.output))
        self.assertNotIn("large_id_abcdefgh",str(logs.output))
        self.assertIn("server error",str(logs.output))
        self.bot.download_file.assert_not_called()
        self.bot.send_document.assert_not_called()
        self.assertIsNone(await self.record())

    async def test_unknown_sizes(self):
        for n,size in enumerate((0,None)):
            self.remote(size=size)
            with self.assertLogs("FantBot", level="WARNING"):
                await b.on_business_message(self.answer(self.original().model_copy(update={"message_id": n+88})),self.bot)
        self.assertEqual(self.bot.send_document.await_count,2)

    async def test_concurrent_replies_and_restart(self):
        self.remote()
        await asyncio.gather(*(b.on_business_message(self.answer(), self.bot) for _ in range(3)))
        await b.init_db()
        await b.on_business_message(self.answer(),self.bot)
        self.bot.download_file.assert_awaited_once()
        self.bot.send_document.assert_awaited_once()
        self.bot.send_message.assert_awaited_once()
        record = await self.record()
        self.assertEqual((record["sender_name"],record["sender_id"],record["message_id"]),("<A>",3,55))
        self.assertTrue(Path(record["file_path"]).exists())
        self.assertEqual(len(list((b.HOME/"saved_media").iterdir())),1)
        again = await b.save_media_record(10,3,55,3,"A",None,"photo",record["file_path"],
                                              connection_id="10",expires_at=self.now+3600)
        self.assertIsNone(again)

    async def test_retry_document(self):
        self.remote()
        self.bot.send_document.side_effect = [TimeoutError("network"),None]
        await b.on_business_message(self.answer(),self.bot)
        self.assertIn("доставка не подтверждена",self.bot.send_message.await_args.args[1])
        await b.on_business_message(self.answer(),self.bot)
        await b.on_business_message(self.answer(),self.bot)
        self.bot.download_file.assert_awaited_once()
        self.assertEqual(self.bot.send_document.await_count,2)
        self.assertEqual(self.bot.send_message.await_count,2)

    async def test_cancel_partial(self):
        self.remote(content=b"x",exc=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            await b.on_business_message(self.answer(),self.bot)
        self.assertIsNone(await self.record())
        self.assertFalse(list((b.HOME/"saved_media").iterdir()))

    async def test_db_failure(self):
        self.remote()
        with patch.object(b,"save_media_record",side_effect=RuntimeError("busy")):
            await b.on_business_message(self.answer(),self.bot)
        self.bot.send_document.assert_not_called()
        self.assertNotIn("Сохранено", self.bot.send_message.await_args.args[1])
        self.assertIsNone(await self.record())
        self.assertFalse(list((b.HOME/"saved_media").iterdir()))

    async def test_media_ttl_and_disconnect(self):
        self.remote()
        await b.on_business_message(self.answer(), self.bot)
        file = Path((await self.record())["file_path"])
        async with b.storage() as db:
            when = (await b.one(db,"SELECT expires_at FROM saved_media_state"))[0]
            self.assertEqual(when, self.now + 86400)
            await db.execute("UPDATE saved_media_state SET expires_at=0")
        await b.prune()
        self.assertFalse(file.exists())
        self.assertIsNone(await self.record())
        await b.on_business_message(self.answer(), self.bot)
        file = Path((await self.record())["file_path"])
        await b.connection(self.bc(10,False),self.bot)
        self.assertFalse(file.exists())
        self.assertIsNone(await self.record())

    async def test_media_opt_out(self):
        self.remote()
        cb = AsyncMock()
        cb.message.chat.id = cb.from_user.id = 10
        await b.on_business_message(self.answer(),self.bot)
        path = Path((await self.record())["file_path"])
        cb.data="opt:clear"
        await b.toggle(cb)
        self.assertFalse(path.exists())
        self.assertIsNone(await self.record())
        cb.data="opt:replies"
        await b.toggle(cb)
        await b.on_business_message(self.answer(),self.bot)
        self.assertIsNone(await self.record())

    async def test_revocation_during_download(self):
        self.remote()
        async def revoke(file, *, destination):
            Path(destination).write_bytes(b"data")
            await b.remove_subscription(10)
        self.bot.download_file.side_effect = revoke
        await b.on_business_message(self.answer(),self.bot)
        self.bot.send_document.assert_not_called()
        self.assertIsNone(await self.record())
        self.assertFalse(list((b.HOME/"saved_media").iterdir()))


    async def test_reply_without_sender(self):
        self.remote()
        photo = self.original().model_copy(update={"from_user": None})
        await b.on_business_message(self.answer(photo), self.bot)
        self.bot.send_document.assert_awaited_once()
        self.assertIsNone((await self.record())["sender_id"])
        self.assertIn("отправлен",b._last_result(await b.get_connection("10")))

    async def test_owner_variants(self):
        from aiogram.types import User, Chat
        self.remote()
        for i,attrs in enumerate([
            {"from_user":None, "sender_chat":Chat(id=10,type="private")},
            {"from_user":None, "sender_business_bot":User(id=88, is_bot=True,first_name="Auto")},
            {"from_user":None, "is_outgoing":True},
            {"sender_business_bot":User(id=88,is_bot=True,first_name="Auto")},
        ]):
            photo=self.original().model_copy(update={"message_id":101+i})
            out=self.answer(photo).model_copy(update=attrs)
            self.assertTrue(b._is_owner_message(out,10))
            await b.on_business_message(out,self.bot)
        self.assertEqual(self.bot.send_document.await_count,4)
        self.assertTrue(all(call.args[0]==10 for call in self.bot.send_document.await_args_list))

    async def test_skip_outgoing_original(self):
        from aiogram.types import User
        p=self.original().model_copy(update={"sender_business_bot":User(id=88,is_bot=True,first_name="Auto")})
        await b.on_business_message(self.answer(p),self.bot)
        self.bot.get_file.assert_not_called()

    async def test_diagnostics_scoped(self):
        await b.on_business_message(self.answer(self.original(has_protected_content=True)), self.bot)
        self.assertIn("ограничил",b._last_result(await b.get_connection("10")))
        self.assertNotIn("ограничил",b._last_result(await b.get_connection("20")))
        await b.on_business_message(self.answer(self.msg(None)),self.bot)
        self.assertIn("file_id",b._last_result(await b.get_connection("10")))
        self.bot.send_document.assert_not_called()



    async def test_one_instance(self):
        with b.polling_lock(b.HOME):
            with self.assertRaisesRegex(SystemExit,"уже запущен"):
                with b.polling_lock(b.HOME):
                    self.fail("duplicate got lock")
        with b.polling_lock(b.HOME):
            self.assertTrue((b.HOME/"polling.lock").exists())

    async def test_smaller_size_when_bad_id(self):
        from aiogram.methods import GetFile
        self.remote()
        self.bot.get_file.side_effect = [
            b.TelegramBadRequest(method=GetFile(file_id="large_id_abcdefgh"),message="wrong file identifier"),
            self.bot.get_file.return_value]
        await b.on_business_message(self.answer(),self.bot)
        self.assertEqual([x.args[0] for x in self.bot.get_file.await_args_list],["large_id_abcdefgh","thumb"])
        self.bot.send_document.assert_awaited_once()

    async def test_protected_reason(self):
        await b.on_business_message(self.answer(self.original(has_protected_content=True)),self.bot)
        self.bot.get_file.assert_not_called()
        self.bot.send_message.assert_awaited_once()
        notice=self.bot.send_message.await_args
        self.assertEqual(notice.args[0],10)
        self.assertIn("has_protected_content",notice.args[1])
        self.assertTrue(notice.kwargs["reply_markup"].inline_keyboard[0][0].copy_text.text)
        self.assertIsNone(await self.record())

    async def test_no_retry_after_denial(self):
        from aiogram.methods import GetFile
        self.bot.get_file.side_effect=b.TelegramBadRequest(method=GetFile(file_id="abc"),message="ACCESS_DENIED")
        await b.on_business_message(self.answer(),self.bot)
        self.bot.get_file.assert_awaited_once()
        self.bot.send_document.assert_not_called()
        self.assertIn("запрос отклонён",self.bot.send_message.await_args.args[1])

    async def test_missing_reply(self):
        await b.on_business_message(self.msg(sender=10),self.bot)
        self.assertFalse(b._owner_events["10"][1])
        self.bot.get_file.assert_not_called()
        await b.on_business_message(self.answer(self.msg("text")),self.bot)
        self.assertTrue(b._owner_events["10"][1])
        self.bot.get_file.assert_not_called()



if __name__ == "__main__":
    unittest.main()

