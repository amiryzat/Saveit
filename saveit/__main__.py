"""python -m saveit            run the app
python -m saveit add NAME [daily items]   invite someone (prints their password once)
python -m saveit remove NAME              revoke them and delete their files"""
import asyncio
import secrets
import shutil
import sys
import time

import uvicorn

from . import config


async def serve():
    server = uvicorn.Server(uvicorn.Config("saveit.app:app", host=config.HOST, port=config.PORT, access_log=False, log_level="warning",
                                           server_header=False, timeout_graceful_shutdown=5))

    async def idle():
        from .app import app
        while config.IDLE_EXIT_MIN:
            await asyncio.sleep(15)
            w = getattr(app.state, "w", None)
            if w and w.db.over_budget() and not w.tasks:  # say so to whoever knocked, then sleep at once: being awake costs money
                server.should_exit = True
                return
            if w and w.idle() and not app.state.h.lock.locked() and time.time() - w.touched > config.IDLE_EXIT_MIN * 60:
                server.should_exit = True  # exit 0: the host stops the machine and wakes it on the next request
                return
    t = asyncio.create_task(idle())
    await server.serve()
    t.cancel()


def main():
    if len(sys.argv) == 1:
        return asyncio.run(serve())
    from .app import hash_pw
    from .db import DB
    db, (cmd, name, *rest) = DB(), sys.argv[1:]
    name = name.strip().lower()
    if cmd == "add":
        pw = secrets.token_urlsafe(12)
        db.insert("users", name=name, pw=hash_pw(pw), admin=0, daily_items=int(rest[0]) if rest else 30, daily_bytes=2 * 1024 * config.MB)
        print(f"{name} can sign in with: {pw}")
    elif cmd == "remove":
        for r in db.all("SELECT i.id FROM items i JOIN users u ON u.id=i.user_id WHERE u.name=? AND u.admin=0", name):
            shutil.rmtree(config.FILES / r["id"], ignore_errors=True)
        print("removed" if db.run("DELETE FROM users WHERE name=? AND admin=0", name) else "no such person")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
