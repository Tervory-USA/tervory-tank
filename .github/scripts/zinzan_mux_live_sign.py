"""Mint the Zin.Zan private Mux lease token with Tank's signer, as zinzan_private_playback.lease does."""
import os
import sys
import time

sys.path.insert(0, "tank")
moot_mux = __import__("moot_mux")

playback = os.environ["PLAYBACK_ID"]
token = moot_mux.mint_playback_jwt(playback, ttl_s=60, now=int(time.time()), environ={
    "MOOT_MUX_SIGNING_KEY_ID": os.environ.get("ZINZAN_MUX_SIGNING_KEY_ID", ""),
    "MOOT_MUX_SIGNING_PRIVATE_KEY": os.environ.get("ZINZAN_MUX_SIGNING_PRIVATE_KEY", ""),
})
url = moot_mux.signed_playback_url(playback, token)
print("::add-mask::" + token)
with open(os.environ["GITHUB_ENV"], "a") as env:
    env.write("MANIFEST=" + url + "\n")
print("Signed a 60-second lease for", playback, "with key", os.environ["ZINZAN_MUX_SIGNING_KEY_ID"][:8] + "...")
