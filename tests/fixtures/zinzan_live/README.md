# Zin.Zan live journey clip

`walk.mp4` is a byte-for-byte copy of tervory-zinzan's `tests/fixtures/video_shop/walk.mp4`
(sha256 fd70733d215a8081b1eaf5efc0c7b57dddce5f47de7992bc594bba50e230e1a9): frames 20 to 69
(five seconds at 10 fps) of OpenCV's `samples/data/vtest.avi`, scaled to 640x480. Source,
licence notes and the regenerate command are in that repo's fixture README.

`.github/workflows/zinzan-private-live-journey.yml` uploads it to the demo store and, when given a
one-time Mux direct-upload URL, to Mux as the signed asset the private Mux binding points at.
The Zin.Zan Worker refuses JSON uploads of tens of megabytes (HTTP 500), so the clip stays small.
