# Knowledge Hub GIF recording

`record.cjs` records the deployed app with Playwright; `make-gif.py` converts
recorded frames to presentation GIFs. `package.json` defines the Node recording
command and Playwright dependency.

Use the exact recording and conversion commands in the
[Knowledge Hub guide](../../README.md), including the widescreen option.
Recording interacts with the demo app; review its actions and target before
running it against a shared deployment.
