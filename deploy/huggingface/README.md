---
title: FontLens API
emoji: 🔤
colorFrom: indigo
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
short_description: Backend for FontLens, the free font identifier
---

The backend of [FontLens](https://github.com/adityaMishra006/fontlens): font identification with OCR,
accounts, the free API, the website inspector and the font creator. The website itself is served
from Vercel, which forwards `/api` and `/v1` here.

This Space is built by `tools/deploy-hf.py` in the GitHub repo. It needs two secrets:

- `FL_DATABASE_URL`: a PostgreSQL connection string (for example from Neon).
- `HF_TOKEN`: a read token that can open the private font dataset.
