"""Bind an in-process Tank app to the environment established by its test fixture."""

import os


def configured_tank(monkeypatch):
    import main

    for name in ("DATABASE_URL", "TANK_API_KEY", "LITELLM_MASTER_KEY"):
        monkeypatch.setattr(main, name, os.environ[name])
    return main
