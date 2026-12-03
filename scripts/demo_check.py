"""Demo check: launches the real `wire relay --dev` command, then drives the
dev profiles 'arjun' and 'mira' as two Wire clients (one headless, one in the
real Textual UI under Textual's test pilot) and exchanges live messages.

Run:  python scripts/demo_check.py
It uses a throwaway WIRE_HOME, so your real profiles are untouched.
"""

import asyncio
import os
import subprocess
import sys
import tempfile
import time

home = tempfile.mkdtemp(prefix="wire-demo-")
os.environ["WIRE_HOME"] = home
PORT = "8799"

from wire.client import WireClient  # noqa: E402
from wire.profile import Profile  # noqa: E402
from wire.store import Store  # noqa: E402
from wire.ui import WireApp  # noqa: E402



async def until(cond, timeout=10, what="condition"):
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise SystemExit(f"FAIL: timed out waiting for {what}")
        await asyncio.sleep(0.05)


async def main():
    # Same as typing `wire relay --dev --port 8799` (python -m wire avoids the .exe launcher).
    relay = subprocess.Popen([sys.executable, "-m", "wire", "relay", "--dev", "--port", PORT],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(100):
            if os.path.exists(os.path.join(home, "profiles", "mira", "config.json")):
                break
            time.sleep(0.1)
        await asyncio.sleep(1)
        print(f"1. `wire relay --dev` running (pid {relay.pid}); dev profiles created in {home}")

        # mira: headless client
        mira_contact = Profile("mira").load().get_contact("arjun")
        mira_store = Store(mira_contact.db_path)
        mira = WireClient(mira_contact, mira_store)
        mira_task = asyncio.create_task(mira.run())

        # arjun: the real Textual UI, driven by the test pilot
        app = WireApp(Profile("arjun").load().get_contact("mira"))
        async with app.run_test(size=(110, 30)) as pilot:
            await until(lambda: app.client.can_send and mira.can_send, what="both online")
            print("2. arjun (Textual UI) and mira connected; header:", app.query_one("#header").render().plain)

            await pilot.press(*"hello mira", "enter")
            await until(lambda: any(m.body == "hello mira" for m in mira_store.recent()), what="mira receives")
            print("3. arjun -> mira: 'hello mira' received by mira")

            await pilot.press(*"half-typed repl")
            draft = app.query_one("#draft")
            before = (draft.value, draft.cursor_position)
            mira.send_text("hi arjun! (arrived while you were typing)")
            await until(lambda: any("arrived while" in m.body for m in app.store.recent()), what="arjun receives")
            await pilot.pause()
            after = (draft.value, draft.cursor_position)
            assert before == after and app.focused is draft, (before, after, app.focused)
            print(f"4. mira -> arjun received mid-draft; draft/cursor unchanged {after}, focus on input")

            out = [m for m in app.store.recent() if m.direction == "out"]
            await until(lambda: app.store.get(out[0].id).status == "delivered", what="delivered")
            print("5. arjun's message marked delivered after mira's ack")

            pic = os.path.join(home, "my test photo.png")
            with open(pic, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n" + os.urandom(300_000))
            draft.value = ""   # discard the half-typed draft from step 4
            await pilot.press(*f"/photo {pic}", "enter")
            await until(lambda: any(m.kind == "photo" for m in mira_store.recent()), what="photo received")
            got = [m for m in mira_store.recent() if m.kind == "photo"][0]
            assert open(got.path, "rb").read() == open(pic, "rb").read()
            await until(lambda: all(m.status == "delivered" for m in app.store.recent()
                                    if m.direction == "out"), what="photo delivered")
            await pilot.pause()
            print(f"6. /photo with spaces in the path: delivered, mira saved {got.path}")
            app.save_screenshot("wire-demo.svg", path=os.path.dirname(os.path.abspath(__file__)))
            lines = [w.render().plain for w in app.query(".line")]
            print("   transcript:", *lines, sep="\n     ")
        mira_task.cancel()
        print("PASS")
    finally:
        relay.terminate()
        log = relay.communicate(timeout=5)[0]
        print("relay output:\n  " + "\n  ".join(log.strip().splitlines()))


asyncio.run(main())
