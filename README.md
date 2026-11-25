# Blackout AI

A Windows Kivy desktop chat app with a Google Colab GPU backend. The source repository is private; credentials are configured locally or through Colab Secrets and are never committed.

## Repository layout

- `desktop/blackout_ai.py` — Windows desktop application.
- `desktop/requirements-desktop.txt` — desktop dependencies.
- `colab/Blackout_GPU_Server.ipynb` — one-cell Colab bootstrap notebook; authenticates to GitHub, pulls the source, and runs the backend.
- `colab/blackout_colab_server.py` — FastAPI model and image-generation server.
- `colab/requirements-colab.txt` — Colab dependencies.
- `.env.example` — names of optional local settings; copy to `.env` and fill on your PC.

## 1. GitHub and Colab secrets

This repository is private (`divitpanchal/chatbot`). In Google Colab, open the notebook and add these two values under the **Secrets** (key) panel:

- `GITHUB_PAT` — a fine-grained GitHub token with access to this repository and **Contents: Read and write**. It is used by Colab to clone/pull the private repository and update `server_endpoint.json`.
- `BLACKOUT_SERVER_TOKEN` — a long random value with at least 24 characters. Use exactly the same value in Blackout AI → GPU Server Settings.

Do not paste either value into the notebook, Python code, or this repository. The notebook uses Git's askpass hook; it does not put the token into the clone URL.

## 2. Gmail App Password for desktop email verification

On your Windows PC, copy `.env.example` to `.env` in the repository root. Fill in:

- `BLACKOUT_SMTP_EMAIL` — the Gmail address used to send verification emails.
- `BLACKOUT_SMTP_APP_PASSWORD` — a newly generated Google App Password for that account.
- `BLACKOUT_GITHUB_PAT` — the same fine-grained GitHub token (optional for desktop URL auto-discovery from this private repo).

The desktop app loads `.env` using `python-dotenv`. `.env` is ignored by Git. Never share it or commit it. Any App Password or token previously pasted into code or chat should be revoked and replaced before use.

## 3. Run Colab

Open `colab/Blackout_GPU_Server.ipynb` from this private repository in Colab, select a GPU runtime, and run its bootstrap cell. The GitHub account used by the token must have access to this repository. Keep the cell running while using the Windows app.

## 4. Run the Windows app

Use Python 3.11 on Windows:

```powershell
cd desktop
py -m pip install -r requirements-desktop.txt
py blackout_ai.py
```

After sign-in, open the GPU pill → **GPU Server Settings**. Paste the same `BLACKOUT_SERVER_TOKEN` and the current Colab tunnel URL if auto-discovery is not available. Save settings.

## 5. Optional private data sync

By default, accounts, chats and dev tokens remain in the local encrypted vault. If you deliberately want cross-device account/token sync, create a separate **private** repository for data, then set `BLACKOUT_GITHUB_PAT` and `BLACKOUT_DATA_REPO` in your local `.env`. Do not point data sync at this source repository; the app intentionally separates source code from the optional private data repository.

## Chat controls

The header has Summarize, Share, and a top-right three-dot menu. The menu supports Pin, Rename, Share, Lock, Move to project, Archive/Unarchive, and Delete. Archived chats are available from the **Archived** sidebar item. Lock is an app-level editing guard, not a separate encryption boundary; the local vault remains the app's data-protection mechanism.

## Security notes

- Revoke and replace credentials that were ever pasted into source code or chat.
- Keep `GITHUB_PAT` and `BLACKOUT_SERVER_TOKEN` in Colab Secrets only.
- Keep the Gmail App Password in the local `.env` file only.
- Keep `.env`, `.Blackout_Vault/`, `Blackout_Exports/`, and `server_endpoint.json` out of commits.
- The Colab API requires the matching `X-Blackout-Token` header. The public Cloudflare tunnel URL alone cannot submit chat requests.
- The Colab T4 runtime is temporary and may disconnect. Restart the notebook manually when that happens.
