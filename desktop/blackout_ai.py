import os, sys, re, json, time, math, hmac, uuid, atexit, random, base64, codecs, secrets, textwrap
import ctypes, hashlib, smtplib, subprocess, threading, webbrowser, urllib.parse
from io import BytesIO
from email.message import EmailMessage
from http.server import HTTPServer, BaseHTTPRequestHandler

# Load private local settings from the project-root .env file (never commit it).
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env"), override=False)
except ImportError:
    pass

# --- KIVY DESKTOP WINDOW CONFIG (MUST RUN BEFORE OTHER KIVY IMPORTS) ---
from kivy.config import Config
Config.set("input", "mouse", "mouse,multitouch_on_demand")
Config.set("graphics", "width", "1360")
Config.set("graphics", "height", "860")
Config.set("graphics", "minimum_width", "1024")
Config.set("graphics", "minimum_height", "700")
Config.set("kivy", "exit_on_escape", "0")

import requests, pyperclip
from PIL import Image as PILImage, ImageDraw, ImageOps, ImageFilter

from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.core.image import Image as CoreImage
from kivy.animation import Animation
from kivy.metrics import dp, sp
from kivy.utils import get_color_from_hex
from kivy.properties import ListProperty
from kivy.graphics import Color, RoundedRectangle, Line
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.floatlayout import FloatLayout
from kivy.uix.anchorlayout import AnchorLayout
from kivy.uix.scrollview import ScrollView
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput
from kivy.uix.behaviors import ButtonBehavior
from kivy.uix.image import Image as KivyImage
from kivy.uix.progressbar import ProgressBar
from kivy.uix.modalview import ModalView

# =====================================================================
# 1. CREDENTIALS & ENCRYPTED APP-ONLY VAULT
# =====================================================================
HARDCODED_CONFIG = {
    # Never commit passwords or access tokens. Set these in the OS environment.
    "smtp_email": os.getenv("BLACKOUT_SMTP_EMAIL", "").strip(),
    "smtp_app_password": os.getenv("BLACKOUT_SMTP_APP_PASSWORD", "").strip(),
    "github_repo": "divitpanchal/chatbot",  # Private source/Colab notebook repository.
    "github_data_repo": os.getenv("BLACKOUT_DATA_REPO", "").strip(),  # Optional PRIVATE data repository.
    "github_pat": os.getenv("BLACKOUT_GITHUB_PAT", "").strip(),
    "server_token": os.getenv("BLACKOUT_SERVER_TOKEN", "").strip(),
    "github_tokens_path": "token",
    "google_client_id": os.getenv("BLACKOUT_GOOGLE_CLIENT_ID", "").strip(),
    "google_client_secret": os.getenv("BLACKOUT_GOOGLE_CLIENT_SECRET", "").strip(),
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VAULT_DIR = os.path.join(BASE_DIR, ".Blackout_Vault")
EXPORTS_DIR = os.path.join(BASE_DIR, "Blackout_Exports")
SESSION_EXPIRY_SECONDS = 7 * 24 * 60 * 60

AUTH_DB_FILE = os.path.join(VAULT_DIR, "auth.blk")
CHATS_DB_FILE = os.path.join(VAULT_DIR, "chats.blk")
MEMORY_DB_FILE = os.path.join(VAULT_DIR, "memories.blk")
LOCAL_TOKENS_FILE = os.path.join(VAULT_DIR, "tokens.blk")
GIST_CACHE_FILE = os.path.join(VAULT_DIR, "gist_id.blk")
CHAT_IMAGES_DIR = os.path.join(VAULT_DIR, "chat_images")
AVATARS_DIR = os.path.join(VAULT_DIR, "avatars")


class AppVault:
    MAGIC = b"BLKVT1"
    _PEPPER = b"BlackoutAI::CarbonVault::2026::9f84a2c1"
    _KEY = None

    @classmethod
    def _key(cls) -> bytes:
        if cls._KEY is None:
            mid = f"{os.getenv('USERNAME', os.getenv('USER', 'u'))}|{os.getenv('COMPUTERNAME', 'h')}|{uuid.getnode()}".encode()
            cls._KEY = hashlib.pbkdf2_hmac("sha256", cls._PEPPER + mid, b"blk_salt_v1", 60000, dklen=32)
        return cls._KEY

    @staticmethod
    def _run_silent(cmd: list):
        try:
            kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if os.name == "nt":
                kw["creationflags"] = 0x08000000
            subprocess.run(cmd, check=False, **kw)
        except Exception:
            pass

    @classmethod
    def unlock_folder(cls):
        os.makedirs(EXPORTS_DIR, exist_ok=True)
        if os.name == "nt" and os.path.exists(VAULT_DIR):
            user = os.getenv("USERNAME", "")
            if user:
                cls._run_silent(["icacls", VAULT_DIR, "/remove:d", user, "/T", "/C", "/Q"])
            cls._run_silent(["attrib", "-h", "-s", VAULT_DIR])
        for d in (VAULT_DIR, CHAT_IMAGES_DIR, AVATARS_DIR):
            os.makedirs(d, exist_ok=True)
        if os.name == "nt":
            cls._run_silent(["attrib", "+h", "+s", VAULT_DIR])
        else:
            try:
                os.chmod(VAULT_DIR, 0o700)
            except Exception:
                pass

    @classmethod
    def lock_folder(cls):
        if not os.path.exists(VAULT_DIR):
            return
        if os.name == "nt":
            user = os.getenv("USERNAME", "")
            cls._run_silent(["attrib", "+h", "+s", VAULT_DIR])
            if user:
                cls._run_silent(["icacls", VAULT_DIR, "/deny", f"{user}:(OI)(CI)(RX,W)", "/Q"])
        else:
            try:
                os.chmod(VAULT_DIR, 0o000)
            except Exception:
                pass

    @classmethod
    def _ks(cls, key: bytes, nonce: bytes, n: int) -> bytes:
        out, c = bytearray(), 0
        while len(out) < n:
            out.extend(hashlib.sha256(key + nonce + c.to_bytes(4, "big")).digest())
            c += 1
        return bytes(out[:n])

    @classmethod
    def write_bytes(cls, path: str, data: bytes):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        k, nonce = cls._key(), os.urandom(16)
        ct = bytes(a ^ b for a, b in zip(data, cls._ks(k, nonce, len(data))))
        tag = hmac.new(k, cls.MAGIC + nonce + ct, hashlib.sha256).digest()
        with open(path, "wb") as f:
            f.write(cls.MAGIC + nonce + tag + ct)

    @classmethod
    def read_bytes(cls, path: str) -> bytes:
        if not os.path.exists(path):
            return b""
        blob = open(path, "rb").read()
        if not blob.startswith(cls.MAGIC) or len(blob) < 54:
            return blob
        k, nonce, tag, ct = cls._key(), blob[6:22], blob[22:54], blob[54:]
        if not hmac.compare_digest(tag, hmac.new(k, cls.MAGIC + nonce + ct, hashlib.sha256).digest()):
            raise ValueError("Vault integrity check failed")
        return bytes(a ^ b for a, b in zip(ct, cls._ks(k, nonce, len(ct))))

    @classmethod
    def write_text(cls, path: str, text: str):
        cls.write_bytes(path, text.encode("utf-8"))

    @classmethod
    def read_text(cls, path: str, default: str = "") -> str:
        try:
            raw = cls.read_bytes(path)
            return raw.decode("utf-8") if raw else default
        except Exception:
            return default

    @classmethod
    def write_json(cls, path: str, obj):
        try:
            cls.write_text(path, json.dumps(obj, indent=2))
        except Exception:
            pass

    @classmethod
    def read_json(cls, path: str, default):
        try:
            t = cls.read_text(path, "")
            return json.loads(t) if t else default
        except Exception:
            return default


AppVault.unlock_folder()
atexit.register(AppVault.lock_folder)

# =====================================================================
# 2. THEMES (DEFAULT: CARBON BLACK)
# =====================================================================
THEMES = {
    "Carbon Black": {
        # Neutral charcoal palette inspired by modern AI chat interfaces.
        "bg_main": "#212121", "bg_sidebar": "#171717", "bg_card": "#2F2F2F",
        "bg_pill": "#303030", "bg_hover": "#3B3B3B", "border": "#404040",
        "fg_primary": "#ECECEC", "fg_body": "#D1D5DB", "fg_muted": "#A1A1AA",
        "accent": "#ECECEC", "accent_text": "#171717", "icon_hex": "#D4D4D8",
    },
    "Midnight Blue": {
        "bg_main": "#070C18", "bg_sidebar": "#0B1326", "bg_card": "#101B33",
        "bg_pill": "#162544", "bg_hover": "#1F335C", "border": "#243B6B",
        "fg_primary": "#EFF6FF", "fg_body": "#CBD9F0", "fg_muted": "#7D95BD",
        "accent": "#60A5FA", "accent_text": "#061021", "icon_hex": "#93C5FD",
    },
    "Deep Abyss": {
        "bg_main": "#040812", "bg_sidebar": "#081021", "bg_card": "#0D172E",
        "bg_pill": "#132242", "bg_hover": "#1B305C", "border": "#1E3461",
        "fg_primary": "#F8FAFC", "fg_body": "#C7D7F2", "fg_muted": "#7088B0",
        "accent": "#38BDF8", "accent_text": "#040812", "icon_hex": "#7DD3FC",
    },
    "Warm Paper": {
        "bg_main": "#F3F4F6", "bg_sidebar": "#E5E7EB", "bg_card": "#FFFFFF",
        "bg_pill": "#E2E5EC", "bg_hover": "#D1D5DB", "border": "#CBD5E1",
        "fg_primary": "#111827", "fg_body": "#1F2937", "fg_muted": "#6B7280",
        "accent": "#18181B", "accent_text": "#FFFFFF", "icon_hex": "#18181B",
    },
}

C_BLACK = C_SIDEBAR = C_CARD = C_PILL = C_HOVER = C_BORDER = C_WHITE = C_SILVER = C_MUTED = C_ACCENT = C_ACCENT_TXT = None
C_ICON_HEX = "#D4D4D8"


def apply_theme(name: str):
    global C_BLACK, C_SIDEBAR, C_CARD, C_PILL, C_HOVER, C_BORDER, C_WHITE, C_SILVER, C_MUTED, C_ACCENT, C_ACCENT_TXT, C_ICON_HEX
    t = THEMES.get(name, THEMES["Carbon Black"])
    C_BLACK, C_SIDEBAR, C_CARD = get_color_from_hex(t["bg_main"]), get_color_from_hex(t["bg_sidebar"]), get_color_from_hex(t["bg_card"])
    C_PILL, C_HOVER, C_BORDER = get_color_from_hex(t["bg_pill"]), get_color_from_hex(t["bg_hover"]), get_color_from_hex(t["border"])
    C_WHITE, C_SILVER, C_MUTED = get_color_from_hex(t["fg_primary"]), get_color_from_hex(t["fg_body"]), get_color_from_hex(t["fg_muted"])
    C_ACCENT, C_ACCENT_TXT, C_ICON_HEX = get_color_from_hex(t["accent"]), get_color_from_hex(t["accent_text"]), t["icon_hex"]
    Window.clearcolor = C_BLACK


apply_theme("Carbon Black")

MODEL_CATALOG = [
    {"title": "Qwen 2.5 3B", "subtitle": "Fastest answers", "key": "qwen-3b", "dev_only": False},
    {"title": "Qwen 2.5 7B", "subtitle": "All-around help", "key": "qwen-7b", "dev_only": False},
    {"title": "DeepSeek-R1 7B", "subtitle": "Advanced reasoning", "key": "deepseek-7b", "dev_only": True},
    {"title": "Qwen 2.5 14B", "subtitle": "Complex tasks", "key": "qwen-14b", "dev_only": True},
]

LANG_EXT = {"python": ".py", "py": ".py", "bash": ".sh", "sh": ".sh", "javascript": ".js", "js": ".js", "ts": ".ts", "html": ".html", "css": ".css", "json": ".json", "cpp": ".cpp", "java": ".java", "go": ".go", "rust": ".rs", "sql": ".sql"}

# =====================================================================
# 3. EMBEDDED COLAB T4 GPU SERVER
# =====================================================================
COLAB_SERVER_CELL_CODE = """The Colab server is loaded from the GitHub repository notebook."""

# =====================================================================
# 4. ENCRYPTED MEMORY & CHAT STORES
# =====================================================================
class UserMemoryStore:
    PATTERNS = [
        (re.compile(r"\bi\s+(?:really\s+)?(?:like|love|enjoy|prefer)\s+([^.,!?\n]{2,55})", re.I), "Likes"),
        (re.compile(r"\bmy\s+favorite\s+([a-zA-Z0-9_ -]{2,25})\s+is\s+([^.,!?\n]{2,45})", re.I), "Fav"),
        (re.compile(r"\bi\s+(?:work\s+with|code\s+in|use)\s+([^.,!?\n]{2,45})", re.I), "Uses"),
        (re.compile(r"\bremember\s+(?:that\s+)?([^.,!?\n]{3,75})", re.I), "Note"),
        (re.compile(r"\bmy\s+name\s+is\s+([a-zA-Z ]{2,35})", re.I), "Name"),
    ]

    @staticmethod
    def load(email: str) -> list:
        return AppVault.read_json(MEMORY_DB_FILE, {}).get((email or "default").strip().lower(), [])

    @staticmethod
    def save(email: str, mems: list):
        d = AppVault.read_json(MEMORY_DB_FILE, {})
        d[(email or "default").strip().lower()] = mems
        AppVault.write_json(MEMORY_DB_FILE, d)

    @classmethod
    def add(cls, email: str, fact: str):
        c = fact.strip().rstrip(".")
        if len(c) < 3: return
        m = cls.load(email)
        if not any(c.lower() == x.lower() for x in m):
            m.append(c); cls.save(email, m)

    @classmethod
    def extract(cls, email: str, text: str):
        for rx, k in cls.PATTERNS:
            for m in rx.finditer(text):
                if k == "Fav": cls.add(email, f"Favorite {m.group(1).strip()}: {m.group(2).strip()}")
                elif k == "Likes" and not m.group(1).strip().lower().startswith(("to know", "to ask")): cls.add(email, f"Likes {m.group(1).strip()}")
                elif k == "Uses": cls.add(email, f"Uses {m.group(1).strip()}")
                elif k == "Name": cls.add(email, f"Name: {m.group(1).strip()}")
                elif k == "Note": cls.add(email, m.group(1).strip().capitalize())


class LocalChatStore:
    @staticmethod
    def load(email: str) -> list:
        return AppVault.read_json(CHATS_DB_FILE, {}).get((email or "").strip().lower(), [])

    @staticmethod
    def save(email: str, sessions: list):
        if not email: return
        d = AppVault.read_json(CHATS_DB_FILE, {})
        d[email.strip().lower()] = sessions
        AppVault.write_json(CHATS_DB_FILE, d)


# =====================================================================
# 5. CHROME SCANNER, GOOGLE OAUTH & T4 GPU COLAB RUNNER
# =====================================================================
class ChromeProfileScanner:
    @classmethod
    def scan(cls, target_email: str) -> dict:
        ud = os.path.expandvars(r"%LocalAppData%\Google\Chrome\User Data")
        ls = os.path.join(ud, "Local State")
        tgt = (target_email or "").strip().lower()
        res = {"profile_dir": "Default", "chosen_email": tgt, "avatar_file": "", "all_profiles": []}
        if not os.path.exists(ls): return res
        try: cache = json.load(open(ls, "r", encoding="utf-8", errors="ignore")).get("profile", {}).get("info_cache", {})
        except Exception: return res

        signed, exact = [], None
        for pf, meta in cache.items():
            emails = [meta.get("user_name", "").strip()] if meta.get("user_name") else []
            pp = os.path.join(ud, pf, "Preferences")
            if os.path.exists(pp):
                try:
                    for a in json.load(open(pp, "r", encoding="utf-8", errors="ignore")).get("account_info", []):
                        em = (a.get("email") or "").strip()
                        if em and em.lower() not in [e.lower() for e in emails]: emails.append(em)
                except Exception: pass
            if not emails: continue
            pic = os.path.join(ud, pf, meta.get("gaia_picture_file_name") or "Google Profile Picture.png")
            if not os.path.exists(pic):
                alt = os.path.join(ud, pf, "Google Profile Picture.png")
                pic = alt if os.path.exists(alt) else ""
            match = next((e for e in emails if e.lower() == tgt), None)
            ch = match or emails[0]
            ent = {"profile_dir": pf, "email": ch, "avatar_file": pic, "name": (meta.get("gaia_name") or meta.get("name") or AuthAndCloudManager.derive_name(ch)).strip(), "active_time": float(meta.get("active_time", 0) or 0)}
            signed.append(ent)
            if match: exact = ent

        signed.sort(key=lambda x: x["active_time"], reverse=True)
        res["all_profiles"] = signed
        pick = exact or (signed[0] if signed else None)
        if pick: res.update({"profile_dir": pick["profile_dir"], "chosen_email": pick["email"], "avatar_file": pick["avatar_file"]})
        if res["avatar_file"] and os.path.exists(res["avatar_file"]):
            try:
                raw_av = open(res["avatar_file"], "rb").read()
                for em in {tgt, res["chosen_email"].lower()}:
                    if em: AppVault.write_bytes(os.path.join(AVATARS_DIR, f"{hashlib.md5(em.encode()).hexdigest()}.bimg"), raw_av)
            except Exception: pass
        return res


class GoogleOAuthLoopbackFlow:
    """Desktop Google OAuth 2.0 sign-in using PKCE and a verified Google ID token."""

    @staticmethod
    def start(client_id: str, client_secret: str, on_ok, on_err):
        def _worker():
            httpd = None
            try:
                state = secrets.token_urlsafe(32)
                nonce = secrets.token_urlsafe(32)
                verifier = secrets.token_urlsafe(64)
                challenge = base64.urlsafe_b64encode(
                    hashlib.sha256(verifier.encode("ascii")).digest()
                ).decode("ascii").rstrip("=")
                result = {"code": None, "state": None, "error": None}

                class _Handler(BaseHTTPRequestHandler):
                    def do_GET(self):
                        parsed = urllib.parse.urlparse(self.path)
                        if parsed.path != "/callback":
                            self.send_response(404)
                            self.end_headers()
                            return
                        qs = urllib.parse.parse_qs(parsed.query)
                        result["code"] = qs.get("code", [None])[0]
                        result["state"] = qs.get("state", [None])[0]
                        result["error"] = qs.get("error", [None])[0]
                        body = (
                            b"<html><body style='background:#09090B;color:#F4F4F5;"
                            b"font-family:sans-serif;text-align:center;padding-top:80px'>"
                            b"<h2>Google sign-in response received</h2>"
                            b"<p>Return to Blackout AI to finish signing in.</p>"
                            b"</body></html>"
                        )
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)

                    def log_message(self, *args):
                        return

                httpd = HTTPServer(("127.0.0.1", 0), _Handler)
                httpd.timeout = 1
                redirect_uri = f"http://127.0.0.1:{httpd.server_address[1]}/callback"
                params = {
                    "client_id": client_id,
                    "redirect_uri": redirect_uri,
                    "response_type": "code",
                    "scope": "openid email profile",
                    "state": state,
                    "nonce": nonce,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "prompt": "select_account",
                }
                auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)
                if not webbrowser.open(auth_url):
                    raise RuntimeError("Could not open your default browser for Google sign-in.")

                deadline = time.monotonic() + 180
                while time.monotonic() < deadline and not (result["code"] or result["error"]):
                    httpd.handle_request()
                httpd.server_close()
                httpd = None

                if not hmac.compare_digest(str(result.get("state") or ""), state):
                    raise RuntimeError("Google sign-in state check failed. Please try again.")
                if result["error"]:
                    raise RuntimeError(f"Google sign-in was cancelled or denied: {result['error']}")
                if not result["code"]:
                    raise RuntimeError("Google sign-in timed out. Please try again.")

                token_payload = {
                    "code": result["code"],
                    "client_id": client_id,
                    "code_verifier": verifier,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                }
                # Desktop OAuth clients are public clients; a client secret is not a
                # reliable security boundary. It is optional and PKCE is always used.
                if client_secret:
                    token_payload["client_secret"] = client_secret
                token_resp = requests.post(
                    "https://oauth2.googleapis.com/token", data=token_payload, timeout=15
                )
                token_resp.raise_for_status()
                tokens = token_resp.json()
                id_token = tokens.get("id_token", "")
                if not id_token:
                    raise RuntimeError("Google did not return an OpenID Connect ID token.")

                # Verify the JWT signature and standard claims locally with Google's
                # maintained auth library (not the tokeninfo debugging endpoint).
                try:
                    from google.oauth2 import id_token as google_id_token
                    from google.auth.transport.requests import Request as GoogleAuthRequest
                except ImportError as exc:
                    raise RuntimeError(
                        "Google sign-in needs google-auth. Install it with: pip install google-auth"
                    ) from exc
                claims = google_id_token.verify_oauth2_token(
                    id_token, GoogleAuthRequest(), client_id
                )
                if claims.get("aud") != client_id:
                    raise RuntimeError("Google ID token audience did not match this application.")
                if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
                    raise RuntimeError("Google ID token issuer is invalid.")
                if int(claims.get("exp", 0)) <= int(time.time()):
                    raise RuntimeError("Google ID token has expired.")
                if claims.get("email_verified") is not True:
                    raise RuntimeError("Google reports that this email address is not verified.")
                if not hmac.compare_digest(str(claims.get("nonce") or ""), nonce):
                    raise RuntimeError("Google ID token nonce check failed.")

                email = (claims.get("email") or "").strip().lower()
                subject = (claims.get("sub") or "").strip()
                if not email or "@" not in email or not subject:
                    raise RuntimeError("Google did not provide a verified account identity.")
                name = (claims.get("name") or AuthAndCloudManager.derive_name(email)).strip()

                picture = claims.get("picture")
                if picture:
                    try:
                        img_resp = requests.get(picture, timeout=8)
                        if img_resp.status_code == 200:
                            avatar_path = os.path.join(
                                AVATARS_DIR, f"{hashlib.md5(email.encode()).hexdigest()}.bimg"
                            )
                            AppVault.write_bytes(avatar_path, img_resp.content)
                    except Exception:
                        pass
                on_ok(email, name)
            except Exception as exc:
                on_err(f"Google sign-in failed: {str(exc)[:180]}")
            finally:
                if httpd is not None:
                    try:
                        httpd.server_close()
                    except Exception:
                        pass

        threading.Thread(target=_worker, daemon=True).start()


class ColabAutoRunner:
    def __init__(self, status_cb, avatar_cb=None):
        self.status_cb, self.avatar_cb = status_cb, avatar_cb
        self.running = self.stop_requested = False

    @staticmethod
    def find_chrome() -> str:
        for p in [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe", r"%LocalAppData%\Google\Chrome\Application\chrome.exe", r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"]:
            ep = os.path.expandvars(p)
            if os.path.exists(ep): return ep
        return ""

    @staticmethod
    def _t4_gist_url() -> tuple:
        repo = (HARDCODED_CONFIG.get("github_repo") or "divitpanchal/chatbot").strip().strip("/")
        notebook_url = f"https://colab.research.google.com/github/{repo}/blob/main/colab/Blackout_GPU_Server.ipynb"
        return notebook_url, True

    def start(self, email: str):
        if self.running: return
        self.running, self.stop_requested = True, False
        threading.Thread(target=self._worker, args=(email,), daemon=True).start()

    def stop(self): self.stop_requested, self.running = True, False

    def _worker(self, email: str):
        """Open Colab minimized; do not inject clicks or keystrokes into the browser.

        The user can restore Chrome from the taskbar to complete Google sign-in,
        accept any Colab prompts, and run the notebook intentionally.
        """
        try:
            info = ChromeProfileScanner.scan(email)
            if self.avatar_cb:
                self.avatar_cb()
            chrome = self.find_chrome()
            url, prebuilt = self._t4_gist_url()
            if chrome:
                args = [
                    chrome,
                    "--new-window",
                    "--start-minimized",
                    f"--profile-directory={info['profile_dir']}",
                    url,
                ]
                kwargs = {
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL,
                }
                if os.name == "nt":
                    startupinfo = subprocess.STARTUPINFO()
                    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    startupinfo.wShowWindow = 7  # SW_SHOWMINNOACTIVE: minimized, still on taskbar
                    kwargs["startupinfo"] = startupinfo
                subprocess.Popen(args, **kwargs)
                self.status_cb("[COLAB] GitHub notebook opened minimized. Restore it and run the server cell.")
            else:
                webbrowser.open(url)
                self.status_cb("[COLAB] Opened the GitHub Colab notebook in your default browser.")
        except Exception as e:
            self.status_cb(f"[COLAB] Could not open Colab ({str(e)[:36]})")
        finally:
            self.running = False


# =====================================================================
# 6. VECTOR ICONS & BOLD SPLIT-PRISM LOGO
# =====================================================================
class VectorIcons:
    @staticmethod
    def tex(img: PILImage.Image):
        b = BytesIO(); img.save(b, format="PNG"); b.seek(0)
        t = CoreImage(b, ext="png").texture; t.min_filter = t.mag_filter = "linear"; return t

    @classmethod
    def logo(cls, size=128):
        for fn in ("logo.png", "blackout_logo.png"):
            p = os.path.join(BASE_DIR, fn)
            if os.path.exists(p):
                try: return cls.tex(PILImage.open(p).convert("RGBA").resize((size, size), PILImage.Resampling.LANCZOS))
                except Exception: pass
        S = 512
        img = PILImage.new("RGBA", (S, S), (0, 0, 0, 0))
        m = PILImage.new("L", (S, S), 0); ImageDraw.Draw(m).rounded_rectangle([24, 24, S - 24, S - 24], radius=116, fill=255)
        img.paste(PILImage.new("RGBA", (S, S), "#0E0E13"), (0, 0), m)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([24, 24, S - 24, S - 24], radius=116, outline="#5A6374", width=14)
        d.rounded_rectangle([34, 34, S - 34, S - 34], radius=106, outline="#272A35", width=4)
        Lo, Li = [(244, 96), (104, 176), (104, 336), (244, 416)], [(238, 152), (154, 200), (154, 312), (238, 360)]
        Ro, Ri = [(268, 96), (408, 176), (408, 336), (268, 416)], [(274, 152), (358, 200), (358, 312), (274, 360)]
        d.polygon(Lo, fill="#1B1E28"); d.polygon(Ro, fill="#191C26")
        d.polygon([Lo[0], Lo[1], Li[1], Li[0]], fill="#323747"); d.polygon([Ro[0], Ro[1], Ri[1], Ri[0]], fill="#2D3242")
        d.polygon(Li, fill="#14161F"); d.polygon(Ri, fill="#12141D")
        for poly in (Lo, Ro): d.polygon(poly, outline="#8A94A8", width=9)
        for poly in (Li, Ri): d.polygon(poly, outline="#6B7487", width=6)
        for a, b in list(zip(Lo, Li)) + list(zip(Ro, Ri)): d.line([a, b], fill="#7B8498", width=7)
        gl = PILImage.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(gl).polygon([(256, 102), (272, 256), (256, 410), (240, 256)], fill=(255, 255, 255, 215))
        img = PILImage.alpha_composite(img, gl.filter(ImageFilter.GaussianBlur(14)))
        sh = PILImage.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(sh).polygon([(256, 98), (267, 256), (256, 414), (245, 256)], fill=(255, 255, 255, 255))
        return cls.tex(PILImage.alpha_composite(img, sh).resize((size, size), PILImage.Resampling.LANCZOS))

    @classmethod
    def _ic(cls, fn, sz=96):
        im = PILImage.new("RGBA", (256, 256), (0, 0, 0, 0)); fn(ImageDraw.Draw(im))
        return cls.tex(im.resize((sz, sz), PILImage.Resampling.LANCZOS))

    @classmethod
    def new_chat(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.arc([28, 36, 212, 220], 25, 305, fill=c, width=18), d.polygon([(184, 34), (220, 70), (128, 162), (82, 170), (90, 124)], outline=c, width=16)))
    @classmethod
    def library(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: [d.rounded_rectangle(b, radius=20, outline=c, width=16) for b in ([34, 34, 112, 112], [144, 34, 222, 112], [34, 144, 112, 222], [144, 144, 222, 222])])
    @classmethod
    def images(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.rounded_rectangle([24, 36, 220, 232], radius=38, outline=c, width=16), d.ellipse([58, 72, 102, 116], fill=c), d.polygon([(36, 220), (88, 148), (126, 186), (168, 126), (208, 220)], fill=c)))
    @classmethod
    def search(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.ellipse([36, 36, 174, 174], outline=c, width=18), d.line([(156, 156), (222, 222)], fill=c, width=22)))
    @classmethod
    def google_g(cls, sz=64): return cls._ic(lambda d: (d.arc([24, 24, 232, 232], 318, 45, fill="#4285F4", width=42), d.arc([24, 24, 232, 232], 45, 145, fill="#34A853", width=42), d.arc([24, 24, 232, 232], 145, 215, fill="#FBBC05", width=42), d.arc([24, 24, 232, 232], 215, 322, fill="#EA4335", width=42), d.rectangle([130, 108, 230, 148], fill="#4285F4")), sz)
    @classmethod
    def user_circle(cls, c="#D4D4D8", sz=64): return cls._ic(lambda d: (d.ellipse([26, 26, 230, 230], outline=c, width=14), d.ellipse([94, 68, 162, 136], outline=c, width=14), d.arc([58, 148, 198, 250], 195, 345, fill=c, width=14)), sz)
    @classmethod
    def dots(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: [d.ellipse([108, y - 20, 148, y + 20], fill=c) for y in (68, 128, 188)])
    @classmethod
    def share(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.line([(72, 128), (180, 66)], fill=c, width=16), d.line([(72, 128), (180, 190)], fill=c, width=16), [d.ellipse([x - 26, y - 26, x + 26, y + 26], fill=c) for x, y in ((66, 128), (184, 64), (184, 192))]))
    @classmethod
    def summarize(cls, c=None):
        c = c or C_ICON_HEX
        def _draw(d):
            d.rounded_rectangle([34, 28, 222, 228], radius=24, outline=c, width=15)
            d.line([(72, 82), (180, 82)], fill=c, width=14)
            d.line([(72, 126), (180, 126)], fill=c, width=14)
            d.line([(72, 170), (145, 170)], fill=c, width=14)
            d.polygon([(190, 150), (201, 174), (226, 178), (207, 195), (212, 220), (190, 207), (168, 220), (173, 195), (154, 178), (179, 174)], fill=c)
        return cls._ic(_draw)
    @classmethod
    def pin(cls, c=None):
        c = c or C_ICON_HEX
        def _draw(d):
            d.line([(128, 36), (128, 124)], fill=c, width=18)
            d.polygon([(72, 40), (184, 40), (164, 104), (146, 126), (110, 126), (92, 104)], outline=c, width=12)
            d.line([(128, 126), (128, 224)], fill=c, width=16)
        return cls._ic(_draw)
    @classmethod
    def lock(cls, c=None):
        c = c or C_ICON_HEX
        def _draw(d):
            d.arc([72, 26, 184, 150], 180, 360, fill=c, width=16)
            d.rounded_rectangle([48, 112, 208, 226], radius=22, outline=c, width=16)
            d.ellipse([112, 148, 144, 180], outline=c, width=10)
            d.line([(128, 178), (128, 198)], fill=c, width=10)
        return cls._ic(_draw)
    @classmethod
    def folder(cls, c=None):
        c = c or C_ICON_HEX
        return cls._ic(lambda d: (d.polygon([(30, 72), (102, 72), (124, 96), (226, 96), (226, 210), (30, 210)], outline=c, width=16), d.line([(30, 110), (226, 110)], fill=c, width=12)))
    @classmethod
    def archive(cls, c=None):
        c = c or C_ICON_HEX
        def _draw(d):
            d.rounded_rectangle([34, 38, 222, 94], radius=12, outline=c, width=14)
            d.rounded_rectangle([48, 96, 208, 220], radius=14, outline=c, width=14)
            d.line([(96, 138), (160, 138)], fill=c, width=15)
        return cls._ic(_draw)

    @classmethod
    def rename(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: d.polygon([(176, 36), (220, 80), (96, 204), (44, 212), (52, 160)], outline=c, width=16))
    @classmethod
    def trash(cls, c="#F87171"): return cls._ic(lambda d: (d.line([(46, 68), (210, 68)], fill=c, width=16), d.rounded_rectangle([94, 38, 162, 68], radius=10, outline=c, width=14), d.rounded_rectangle([66, 72, 190, 218], radius=18, outline=c, width=16), d.line([(106, 106), (106, 184)], fill=c, width=14), d.line([(150, 106), (150, 184)], fill=c, width=14)))
    @classmethod
    def gear(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: ([d.line([(128 + math.cos(i * math.pi / 4) * 64, 128 + math.sin(i * math.pi / 4) * 64), (128 + math.cos(i * math.pi / 4) * 100, 128 + math.sin(i * math.pi / 4) * 100)], fill=c, width=22) for i in range(8)], d.ellipse([58, 58, 198, 198], outline=c, width=18), d.ellipse([96, 96, 160, 160], fill=c)))
    @classmethod
    def plus(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.line([(128, 52), (128, 204)], fill=c, width=24), d.line([(52, 128), (204, 128)], fill=c, width=24)))
    @classmethod
    def up_arrow(cls, c="#FFFFFF"): return cls._ic(lambda d: (d.line([(128, 198), (128, 58)], fill=c, width=24), d.line([(66, 120), (128, 58)], fill=c, width=24), d.line([(190, 120), (128, 58)], fill=c, width=24)))
    @classmethod
    def send_arrow(cls, c="#09090B"): return cls._ic(lambda d: (d.line([(56, 200), (200, 56)], fill=c, width=24), d.line([(96, 56), (200, 56)], fill=c, width=24), d.line([(200, 56), (200, 160)], fill=c, width=24)))
    @classmethod
    def sidebar(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.rounded_rectangle([28, 36, 228, 220], radius=30, outline=c, width=16), d.line([(96, 42), (96, 214)], fill=c, width=16), d.rectangle([38, 48, 88, 208], fill=c)))
    @classmethod
    def bolt(cls, c="#09090B"): return cls._ic(lambda d: d.polygon([(148, 20), (52, 142), (124, 142), (104, 236), (204, 110), (132, 110)], fill=c))
    @classmethod
    def close_x(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.line([(56, 56), (200, 200)], fill=c, width=22), d.line([(200, 56), (56, 200)], fill=c, width=22)))
    @classmethod
    def check(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.line([(44, 134), (104, 194)], fill=c, width=22), d.line([(100, 194), (214, 68)], fill=c, width=22)))
    @classmethod
    def sparkle(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: d.polygon([(128, 36), (156, 100), (220, 128), (156, 156), (128, 220), (100, 156), (36, 128), (100, 100)], fill=c))
    @classmethod
    def clock(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.ellipse([28, 28, 228, 228], outline=c, width=16), d.line([(128, 70), (128, 132)], fill=c, width=16), d.line([(128, 132), (172, 158)], fill=c, width=16)))
    @classmethod
    def download(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.ellipse([24, 24, 232, 232], outline=c, width=15), d.line([(128, 72), (128, 174)], fill=c, width=16), d.line([(86, 134), (128, 176)], fill=c, width=16), d.line([(170, 134), (128, 176)], fill=c, width=16)))
    @classmethod
    def copy(cls, c=None): c = c or C_ICON_HEX; return cls._ic(lambda d: (d.rounded_rectangle([42, 36, 168, 182], radius=24, outline=c, width=15), d.rounded_rectangle([84, 74, 214, 220], radius=24, fill=(16, 16, 20, 255), outline=c, width=15)))

    @classmethod
    def rounded_thumb(cls, path: str, is_img: bool, sz=180):
        S, raw = 256, None
        if is_img and path and os.path.exists(path):
            try: raw = ImageOps.fit(PILImage.open(path).convert("RGBA"), (S, S), PILImage.Resampling.LANCZOS)
            except Exception: raw = None
        if raw is None:
            raw = PILImage.new("RGBA", (S, S), "#1E1E26"); d = ImageDraw.Draw(raw)
            d.rounded_rectangle([54, 34, 202, 222], radius=24, outline="#A1A1AA", width=12)
            d.line([(86, 96), (170, 96)], fill="#F4F4F5", width=12); d.line([(86, 134), (170, 134)], fill="#A1A1AA", width=12)
        m = PILImage.new("L", (S, S), 0); ImageDraw.Draw(m).rounded_rectangle([0, 0, S, S], radius=40, fill=255)
        out = PILImage.new("RGBA", (S, S), (0, 0, 0, 0)); out.paste(raw, (0, 0), m)
        return cls.tex(out.resize((sz, sz), PILImage.Resampling.LANCZOS))

    @classmethod
    def avatar(cls, udict=None, path="", sz=128):
        def _circ(im):
            S = 256; r = ImageOps.fit(im.convert("RGBA"), (S, S), PILImage.Resampling.LANCZOS)
            m = PILImage.new("L", (S, S), 0); ImageDraw.Draw(m).ellipse([6, 6, S - 6, S - 6], fill=255)
            o = PILImage.new("RGBA", (S, S), (0, 0, 0, 0)); o.paste(r, (0, 0), m)
            ImageDraw.Draw(o).ellipse([4, 4, S - 4, S - 4], outline="#3F3F46", width=4)
            return cls.tex(o.resize((sz, sz), PILImage.Resampling.LANCZOS))
        if path and os.path.exists(path):
            try: return _circ(PILImage.open(path))
            except Exception: pass
        em = (udict.get("email", "") if udict else "").strip().lower()
        vp = os.path.join(AVATARS_DIR, f"{hashlib.md5(em.encode()).hexdigest()}.bimg") if em else ""
        if vp and os.path.exists(vp):
            try: return _circ(PILImage.open(BytesIO(AppVault.read_bytes(vp))))
            except Exception: pass
        if em:
            ChromeProfileScanner.scan(em)
            if os.path.exists(vp):
                try: return _circ(PILImage.open(BytesIO(AppVault.read_bytes(vp))))
                except Exception: pass
        r = PILImage.new("RGBA", (256, 256), "#1E1E26"); d = ImageDraw.Draw(r)
        d.ellipse([38, 162, 218, 310], fill="#A1A1AA"); d.ellipse([78, 50, 178, 160], fill="#D4D4D8")
        return _circ(r)


# =====================================================================
# 7. AUTHENTICATION, 2FA & GITHUB TOKEN MANAGER
# =====================================================================
class AuthAndCloudManager:
    def __init__(self):
        if not os.path.exists(LOCAL_TOKENS_FILE):
            AppVault.write_text(LOCAL_TOKENS_FILE, "# Blackout AI Dev Tokens\n")
        self.data = {"config": HARDCODED_CONFIG.copy(), "users": {}, "last_logged_in": "", "last_active_ts": 0, "remember_me": True, "cached_server_url": "", "theme": "Carbon Black"}
        sv = AppVault.read_json(AUTH_DB_FILE, {})
        if isinstance(sv, dict):
            self.data["config"].update(sv.get("config", {})); self.data["users"].update(sv.get("users", {}))
            for k in ("last_logged_in", "last_active_ts", "remember_me", "cached_server_url", "theme"):
                if k in sv: self.data[k] = sv[k]
        # Clear credentials that were previously embedded in source or saved config.
        # Re-supply private values through environment variables when required.
        self.data["config"]["smtp_email"] = os.getenv("BLACKOUT_SMTP_EMAIL", "").strip()
        self.data["config"]["smtp_app_password"] = os.getenv("BLACKOUT_SMTP_APP_PASSWORD", "").strip()
        self.data["config"]["github_pat"] = os.getenv("BLACKOUT_GITHUB_PAT", "").strip()
        self.data["config"]["github_data_repo"] = os.getenv("BLACKOUT_DATA_REPO", "").strip()
        for k, v in HARDCODED_CONFIG.items():
            if v: self.data["config"][k] = v
        if self.data.get("theme") not in THEMES: self.data["theme"] = "Carbon Black"
        self.save()

    def save(self): AppVault.write_json(AUTH_DB_FILE, self.data)
    def _gh(self) -> bool:
        # User records and dev tokens may only sync to a separately configured PRIVATE repo.
        c = self.data.get("config", {})
        data_repo = (c.get("github_data_repo") or "").strip()
        source_repo = (c.get("github_repo") or "").strip()
        return bool(c.get("github_pat", "").strip() and data_repo and data_repo != source_repo)

    def fetch_colab_url(self) -> str:
        """Read the public server URL pointer from the configured GitHub repository."""
        repo = (self.data.get("config", {}).get("github_repo") or "").strip().strip("/")
        if not repo or "/" not in repo:
            return self.data.get("cached_server_url", "")
        try:
            headers = {"Accept": "application/vnd.github+json", "Cache-Control": "no-cache"}
            pat = (self.data.get("config", {}).get("github_pat") or "").strip()
            if pat:
                headers["Authorization"] = f"Bearer {pat}"
            api = f"https://api.github.com/repos/{repo}/contents/server_endpoint.json"
            r = requests.get(api, timeout=8, headers=headers)
            if r.status_code == 200:
                payload = r.json()
                encoded = payload.get("content", "")
                endpoint = json.loads(base64.b64decode(encoded).decode("utf-8")) if encoded else {}
                u = (endpoint.get("url") or "").strip().rstrip("/")
                if u.startswith("https://"):
                    self.data["cached_server_url"] = u
                    self.save()
                    return u
        except Exception:
            pass
        return self.data.get("cached_server_url", "")

    def check_auto_login(self):
        self.sync_from_github()
        em, ts = self.data.get("last_logged_in", "").strip().lower(), float(self.data.get("last_active_ts", 0))
        if not em or not self.data.get("remember_me", True) or em not in self.data["users"]: return None, ""
        if ts > 0 and (time.time() - ts) > SESSION_EXPIRY_SECONDS:
            u = self.data["users"][em]
            if u.get("dev_mode") and u.get("redeemed_token"): self.finalize_token_used(u["redeemed_token"], u)
            self.data["last_logged_in"], self.data["last_active_ts"] = "", 0; self.save()
            return None, "Session expired after 7 days. Please sign in again."
        self.data["last_active_ts"] = time.time(); self.save()
        return self.data["users"][em], ""

    def touch(self): self.data["last_active_ts"] = time.time(); self.save()
    @staticmethod
    def hash_pw(pw: str, salt: str = None) -> str:
        salt = salt or os.urandom(8).hex()
        return f"{salt}${hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 100000).hex()}"
    def verify_pw(self, pw: str, st: str) -> bool: return "$" in st and self.hash_pw(pw, st.split("$", 1)[0]) == st
    @staticmethod
    def derive_name(em: str) -> str: return " ".join(p.capitalize() for p in re.split(r"[._\-0-9]+", em.split("@")[0]) if p) or "Blackout User"

    def sync_from_github(self):
        if not self._gh(): return
        c = self.data["config"]
        try:
            r = requests.get(f"https://api.github.com/repos/{c['github_data_repo']}/contents/users.json", headers={"Authorization": f"Bearer {c['github_pat']}", "Accept": "application/vnd.github+json"}, timeout=6)
            if r.status_code == 200: self.data["users"].update(json.loads(base64.b64decode(r.json().get("content", "")).decode())); self.save()
        except Exception: pass

    def sync_to_github(self):
        self.save()
        if not self._gh(): return
        c = self.data["config"]
        def _bg():
            try:
                u, h = f"https://api.github.com/repos/{c['github_data_repo']}/contents/users.json", {"Authorization": f"Bearer {c['github_pat']}", "Accept": "application/vnd.github+json"}
                rg = requests.get(u, headers=h, timeout=6)
                b = {"message": "Sync users", "content": base64.b64encode(json.dumps(self.data["users"], indent=2).encode()).decode()}
                if rg.status_code == 200: b["sha"] = rg.json().get("sha")
                requests.put(u, headers=h, json=b, timeout=8)
            except Exception: pass
        threading.Thread(target=_bg, daemon=True).start()

    def validate_login(self, em: str, pw: str) -> tuple:
        em = em.strip().lower()
        if "@" not in em: return False, "Enter a valid email address."
        if len(pw) < 4: return False, "Password must be at least 4 characters."
        self.sync_from_github()
        ex = self.data["users"].get(em)
        if ex and not self.verify_pw(pw, ex.get("password_hash", "")): return False, "Incorrect password."
        return True, em

    def finalize_login(self, em: str, pw: str = "", name: str = ""):
        em = em.strip().lower()
        if em not in self.data["users"]:
            self.data["users"][em] = {"email": em, "name": name or self.derive_name(em), "password_hash": self.hash_pw(pw or os.urandom(16).hex()), "dev_mode": False, "redeemed_token": "", "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        else:
            if pw: self.data["users"][em]["password_hash"] = self.hash_pw(pw)
            if name: self.data["users"][em]["name"] = name
        self.data["last_logged_in"], self.data["last_active_ts"], self.data["remember_me"] = em, time.time(), True
        self.sync_to_github(); return self.data["users"][em]

    def send_otp(self, to_em: str) -> tuple:
        otp = str(random.randint(100000, 999999))
        su, spw = self.data["config"].get("smtp_email", "").strip(), self.data["config"].get("smtp_app_password", "").strip().replace(" ", "")
        if su and spw:
            try:
                m = EmailMessage(); m["Subject"], m["From"], m["To"] = f"BLACKOUT AI // 2FA Code: {otp}", f"Blackout AI <{su}>", to_em
                m.set_content(f"Your 6-digit 2FA verification code for BLACKOUT AI is:\n\n    {otp}\n")
                with smtplib.SMTP("smtp.gmail.com", 587, timeout=10) as s: s.starttls(); s.login(su, spw); s.send_message(m)
                return otp, f"6-digit 2FA code sent to {to_em}"
            except Exception as e: print(f"[OTP FALLBACK]: {otp} ({e})", flush=True)
        return otp, f"Terminal Fallback OTP: {otp}"

    def _read_toks(self):
        if self._gh():
            c = self.data["config"]
            try:
                r = requests.get(f"https://api.github.com/repos/{c['github_data_repo']}/contents/{c['github_tokens_path']}", headers={"Authorization": f"Bearer {c['github_pat']}", "Accept": "application/vnd.github+json"}, timeout=6)
                if r.status_code == 200:
                    j = r.json(); txt = base64.b64decode(j["content"]).decode(); AppVault.write_text(LOCAL_TOKENS_FILE, txt); return txt, j.get("sha")
            except Exception: pass
        return AppVault.read_text(LOCAL_TOKENS_FILE, ""), None

    def _write_toks(self, txt: str, sha=None, msg="Update token"):
        AppVault.write_text(LOCAL_TOKENS_FILE, txt)
        if self._gh():
            c = self.data["config"]
            try:
                u, h = f"https://api.github.com/repos/{c['github_data_repo']}/contents/{c['github_tokens_path']}", {"Authorization": f"Bearer {c['github_pat']}", "Accept": "application/vnd.github+json"}
                if not sha:
                    rg = requests.get(u, headers=h, timeout=6); sha = rg.json().get("sha") if rg.status_code == 200 else None
                b = {"message": msg, "content": base64.b64encode(txt.encode()).decode()}
                if sha: b["sha"] = sha
                requests.put(u, headers=h, json=b, timeout=8)
            except Exception: pass

    @staticmethod
    def _parse_tok(line: str):
        s = line.strip(); m = re.match(r"^(\d+\.\s*)(.*)$", s)
        pre, rest = (m.group(1), m.group(2).strip()) if m else ("", s)
        for suf, st in ((":using", "using"), (":used", "used")):
            if rest.endswith(suf): return pre, rest[:-len(suf)].strip(), st
        return pre, rest, "available"

    def redeem_token(self, raw: str) -> tuple:
        clean = re.sub(r"^\d+\.\s*", "", raw.strip()).split(":", 1)[0].strip()
        if not clean: return False, "Enter a valid Dev Token."
        txt, sha = self._read_toks(); out, found = [], False
        for l in txt.splitlines():
            s = l.strip()
            if not s or s.startswith("#"): out.append(l); continue
            pre, key, st = self._parse_tok(s)
            if key == clean:
                if st != "available": return False, f"Token already {st}."
                out.append(f"{pre}{key}:using"); found = True
            else: out.append(l)
        if not found: return False, "Token not found in repo."
        self._write_toks("\n".join(out) + "\n", sha, f"Lock {clean}:using")
        return True, f"Dev Mode Unlocked! ({clean[:12]}...:using)"

    def finalize_token_used(self, raw: str, udict: dict = None):
        clean = re.sub(r"^\d+\.\s*", "", (raw or "").strip()).split(":", 1)[0].strip()
        if not clean: return
        txt, sha = self._read_toks()
        out = [f"{self._parse_tok(l)[0]}{self._parse_tok(l)[1]}:used" if l.strip() and not l.strip().startswith("#") and self._parse_tok(l)[1] == clean else l for l in txt.splitlines()]
        self._write_toks("\n".join(out) + "\n", sha, f"Finalize {clean}:used")
        if udict is not None:
            udict["dev_mode"], udict["redeemed_token"] = False, ""
            if udict.get("email"): self.data["users"][udict["email"]] = udict
            self.sync_to_github()


# =====================================================================
# 8. KIVY UI COMPONENTS
# =====================================================================
class CurvedBox(BoxLayout):
    bg_rgba = ListProperty([0.09, 0.09, 0.11, 1.0])
    bd_rgba = ListProperty([0.16, 0.16, 0.21, 1.0])

    def __init__(self, bg_color=None, border_color=None, radius=18, border_width=1.0, **kw):
        super().__init__(**kw)
        self.bg_rgba = list(bg_color if bg_color is not None else C_CARD)
        self.bd_rgba = list(border_color) if border_color is not None else [0, 0, 0, 0]
        self.radius = [dp(radius)] if isinstance(radius, (int, float)) else radius
        self.border_width = border_width
        with self.canvas.before:
            self._c_bg = Color(*self.bg_rgba); self._rect = RoundedRectangle(pos=self.pos, size=self.size, radius=self.radius)
            self._c_bd = Color(*self.bd_rgba); self._line = Line(rounded_rectangle=(self.x, self.y, self.width, self.height, self.radius[0]), width=border_width)
        self.bind(pos=self._sync, size=self._sync, bg_rgba=lambda i, v: setattr(self._c_bg, "rgba", v), bd_rgba=lambda i, v: setattr(self._c_bd, "rgba", v))

    def _sync(self, *a):
        self._rect.pos, self._rect.size = self.pos, self.size
        self._line.rounded_rectangle = (self.x, self.y, self.width, self.height, self.radius[0])

    def animate_bg(self, rgba, d=0.14):
        Animation.cancel_all(self, "bg_rgba"); Animation(bg_rgba=list(rgba), d=d, t="out_quad").start(self)


class CurvedButton(ButtonBehavior, CurvedBox):
    def __init__(self, text="", icon_tex=None, right_icon_tex=None, bg_color=None, hover_color=None, text_color=None, border_color=None, radius=12, font_size=13, bold=True, align_left=False, **kw):
        bg = bg_color if bg_color is not None else C_PILL
        hv = hover_color if hover_color is not None else C_HOVER
        tx = text_color if text_color is not None else C_WHITE
        bd = border_color if border_color is not None else C_BORDER
        super().__init__(bg_color=bg, border_color=bd, radius=radius, **kw)
        self.base_bg, self.hover_bg, self.is_hovered = list(bg), list(hv), False
        self.orientation, self.padding, self.spacing = "horizontal", [dp(14), dp(6)], dp(10)
        if icon_tex: self.add_widget(KivyImage(texture=icon_tex, size_hint=(None, None), size=(dp(19), dp(19)), pos_hint={"center_y": 0.5}, fit_mode="contain"))
        self.lbl = Label(text=text, color=tx, font_size=sp(font_size), bold=bold, halign="left" if align_left else "center", valign="middle")
        if align_left: self.lbl.bind(size=lambda i, v: setattr(i, "text_size", v))
        self.add_widget(self.lbl)
        if right_icon_tex: self.add_widget(KivyImage(texture=right_icon_tex, size_hint=(None, None), size=(dp(15), dp(15)), pos_hint={"center_y": 0.5}, fit_mode="contain"))
        Window.bind(mouse_pos=self._hover)

    def set_palette(self, bg, hv, tx): self.base_bg, self.hover_bg, self.lbl.color = list(bg), list(hv), list(tx); self.animate_bg(self.hover_bg if self.is_hovered else self.base_bg)
    def _hover(self, win, pos):
        if not self.get_root_window(): return
        ins = self.collide_point(*self.to_widget(*pos))
        if ins != self.is_hovered: self.is_hovered = ins; self.animate_bg(self.hover_bg if ins else self.base_bg)
    def on_press(self): Animation(opacity=0.75, d=0.05).start(self)
    def on_release(self): Animation(opacity=1.0, d=0.14, t="out_quad").start(self)
    def set_text(self, t: str): self.lbl.text = t


class CircleIconBtn(ButtonBehavior, AnchorLayout):
    bg_rgba = ListProperty([0, 0, 0, 0])
    def __init__(self, texture, bg_color=(0, 0, 0, 0), hover_color=None, size_px=30, icon_px=17, **kw):
        super().__init__(size_hint=(None, None), size=(dp(size_px), dp(size_px)), pos_hint={"center_y": 0.5}, **kw)
        self.base_bg, self.hover_bg, self.bg_rgba, self.is_hovered = list(bg_color), list(hover_color if hover_color is not None else C_HOVER), list(bg_color), False
        with self.canvas.before:
            self._c = Color(*self.bg_rgba); self._r = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(size_px / 2)])
        self.bind(pos=self._sync, size=self._sync, bg_rgba=lambda i, v: setattr(self._c, "rgba", v))
        self.img = KivyImage(texture=texture, size_hint=(None, None), size=(dp(icon_px), dp(icon_px)), fit_mode="contain")
        self.add_widget(self.img); Window.bind(mouse_pos=self._hover)
    def _sync(self, *a): self._r.pos, self._r.size, self._r.radius = self.pos, self.size, [self.height / 2]
    def _hover(self, win, pos):
        if not self.get_root_window(): return
        ins = self.collide_point(*self.to_widget(*pos))
        if ins != self.is_hovered:
            self.is_hovered = ins; Animation.cancel_all(self, "bg_rgba")
            Animation(bg_rgba=self.hover_bg if ins else self.base_bg, d=0.12, t="out_quad").start(self)


class IconActionBtn(ButtonBehavior, AnchorLayout):
    def __init__(self, texture, **kw):
        super().__init__(size_hint=(None, None), size=(dp(34), dp(34)), **kw)
        self.img = KivyImage(texture=texture, size_hint=(None, None), size=(dp(19), dp(19)), fit_mode="contain")
        self.add_widget(self.img)
    def flash(self): (Animation(opacity=0.2, d=0.07) + Animation(opacity=1.0, d=0.18, t="out_quad")).start(self.img)


class GoogleAccountRow(ButtonBehavior, CurvedBox):
    def __init__(self, av_tex, name: str, email: str = "", **kw):
        base, hv = get_color_from_hex("#101014"), get_color_from_hex("#1E1E26")
        super().__init__(orientation="horizontal", bg_color=base, border_color=None, radius=10, padding=[dp(10), dp(10)], spacing=dp(14), size_hint_y=None, height=dp(62), **kw)
        self.base_bg, self.hover_bg, self.is_hovered = list(base), list(hv), False
        self.add_widget(KivyImage(texture=av_tex, size_hint=(None, None), size=(dp(34), dp(34)), pos_hint={"center_y": 0.5}))
        col = BoxLayout(orientation="vertical", pos_hint={"center_y": 0.5}, spacing=dp(2))
        n = Label(text=name, color=get_color_from_hex("#F4F4F5"), font_size=sp(14), bold=True, halign="left", valign="bottom" if email else "middle")
        n.bind(size=lambda i, v: setattr(i, "text_size", v)); col.add_widget(n)
        if email:
            e = Label(text=email, color=get_color_from_hex("#A1A1AA"), font_size=sp(12), halign="left", valign="top")
            e.bind(size=lambda i, v: setattr(i, "text_size", v)); col.add_widget(e)
        self.add_widget(col); Window.bind(mouse_pos=self._hover)
    def _hover(self, win, pos):
        if not self.get_root_window(): return
        ins = self.collide_point(*self.to_widget(*pos))
        if ins != self.is_hovered: self.is_hovered = ins; self.animate_bg(self.hover_bg if ins else self.base_bg, 0.12)


class AttachmentPreviewTile(FloatLayout):
    """Click to view image; hover to reveal circular X remove button and filename strip."""
    def __init__(self, att: dict, on_remove, on_preview, **kw):
        super().__init__(size_hint=(None, None), size=(dp(84), dp(84)), **kw)
        self.is_hovered = False
        self.add_widget(KivyImage(texture=VectorIcons.rounded_thumb(att.get("path", ""), att.get("is_image", False)), size_hint=(1, 1), pos_hint={"x": 0, "y": 0}, fit_mode="cover"))
        hit = CurvedButton(text="", bg_color=(0, 0, 0, 0), hover_color=(0, 0, 0, 0), border_color=C_BORDER, radius=14, size_hint=(1, 1), pos_hint={"x": 0, "y": 0})
        hit.bind(on_release=lambda *a: on_preview(att)); self.add_widget(hit)

        self.name_bar = CurvedBox(bg_color=(0.04, 0.04, 0.06, 0.90), border_color=None, radius=[0, 0, 13, 13], padding=[dp(5), dp(2)], size_hint=(1, None), height=dp(24), pos_hint={"x": 0, "y": 0}, opacity=0)
        nl = Label(text=att.get("name", "file"), color=get_color_from_hex("#F4F4F5"), font_size=sp(10), bold=True, halign="center", valign="middle", shorten=True, shorten_from="right")
        nl.bind(size=lambda i, v: setattr(i, "text_size", v)); self.name_bar.add_widget(nl); self.add_widget(self.name_bar)

        self.rm = CircleIconBtn(VectorIcons.close_x("#FFFFFF"), (0.08, 0.08, 0.11, 0.92), (0.86, 0.22, 0.27, 1.0), 24, 12)
        self.rm.pos_hint, self.rm.opacity, self.rm.disabled = {"right": 0.96, "top": 0.96}, 0, True
        self.rm.bind(on_release=lambda *a: on_remove(att)); self.add_widget(self.rm)
        Window.bind(mouse_pos=self._hover)
        self.bind(parent=lambda i, p: Window.unbind(mouse_pos=self._hover) if p is None else None)

    def _hover(self, win, pos):
        if not self.get_root_window(): return
        ins = self.collide_point(*self.to_widget(*pos))
        if ins != self.is_hovered:
            self.is_hovered, self.rm.disabled = ins, not ins
            op = 1.0 if ins else 0.0
            Animation.cancel_all(self.rm, "opacity"); Animation.cancel_all(self.name_bar, "opacity")
            Animation(opacity=op, d=0.14, t="out_quad").start(self.rm); Animation(opacity=op, d=0.14, t="out_quad").start(self.name_bar)


class SidebarChatRow(CurvedBox):
    def __init__(self, title: str, active: bool, on_sel, on_menu, **kw):
        base = list(C_PILL if active else C_SIDEBAR)
        super().__init__(orientation="horizontal", bg_color=base, border_color=C_BORDER if active else None, radius=19, padding=[dp(12), dp(3), dp(5), dp(3)], spacing=dp(4), size_hint_y=None, height=dp(38), **kw)
        self.base_bg, self.hover_bg, self.active, self.is_hovered = base, list(C_HOVER), active, False
        tb = CurvedButton(text=title, bg_color=(0, 0, 0, 0), hover_color=(0, 0, 0, 0), text_color=C_WHITE if active else C_SILVER, border_color=None, radius=14, font_size=12, bold=active, align_left=True)
        tb.padding, tb.lbl.shorten, tb.lbl.shorten_from = [dp(2), dp(0)], True, "right"
        tb.bind(on_release=lambda *a: on_sel()); self.add_widget(tb)
        self.dots = CircleIconBtn(VectorIcons.dots("#F4F4F5" if active else C_ICON_HEX), list(C_CARD) if active else [0, 0, 0, 0], C_BORDER)
        self.dots.opacity = 1.0 if active else 0.0; self.dots.bind(on_release=lambda b: on_menu(b)); self.add_widget(self.dots)
        Window.bind(mouse_pos=self._hover)
    def _hover(self, win, pos):
        if not self.get_root_window(): return
        ins = self.collide_point(*self.to_widget(*pos))
        if ins != self.is_hovered:
            self.is_hovered = ins; self.animate_bg(self.hover_bg if ins else self.base_bg, 0.12)
            if not self.active: Animation(opacity=1.0 if ins else 0.0, d=0.12).start(self.dots)


class CodeBlockCard(CurvedBox):
    def __init__(self, lang: str, code: str, cb=None, **kw):
        super().__init__(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER, radius=18, padding=[dp(18), dp(14), dp(18), dp(16)], spacing=dp(10), size_hint_y=None, **kw)
        self.lang, self.code, self.cb = (lang or "Code").strip().capitalize(), code.strip("\n"), cb
        hdr = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(28))
        ll = Label(text=self.lang, color=C_WHITE, font_size=sp(13), bold=True, halign="left", valign="middle")
        ll.bind(size=lambda i, v: setattr(i, "text_size", v)); hdr.add_widget(ll)
        dl = IconActionBtn(VectorIcons.download()); dl.bind(on_release=lambda *a: self._dl(dl))
        cp = IconActionBtn(VectorIcons.copy()); cp.bind(on_release=lambda *a: self._cp(cp))
        hdr.add_widget(dl); hdr.add_widget(cp); self.add_widget(hdr)
        self.cl = Label(text=self.code, color=C_SILVER, font_name="RobotoMono-Regular", font_size=sp(13), halign="left", valign="top", size_hint_y=None)
        self.cl.bind(width=lambda i, w: setattr(i, "text_size", (w, None)), texture_size=lambda i, ts: (setattr(self.cl, "height", max(dp(24), ts[1] + dp(6))), setattr(self, "height", self.cl.height + dp(68))))
        self.add_widget(self.cl)
    def _cp(self, b): b.flash(); pyperclip.copy(self.code); (self.cb and self.cb(f"[COPIED] {self.lang.upper()} snippet copied"))
    def _dl(self, b):
        b.flash(); fn = f"snippet_{int(time.time())}{LANG_EXT.get(self.lang.lower(), '.txt')}"
        open(os.path.join(EXPORTS_DIR, fn), "w", encoding="utf-8").write(self.code + "\n")
        if self.cb: self.cb(f"[EXPORTED] Saved {fn} to Blackout_Exports/")


class InlineImageCard(CurvedBox):
    def __init__(self, path: str, prompt: str, cb=None, on_view=None, **kw):
        super().__init__(orientation="vertical", bg_color=C_CARD, border_color=C_BORDER, radius=18, padding=dp(14), spacing=dp(10), size_hint=(None, None), size=(dp(440), dp(490)), **kw)
        self.path, self.cb = path, cb
        wrap = FloatLayout(size_hint=(1, 1))
        wrap.add_widget(KivyImage(texture=VectorIcons.tex(PILImage.open(BytesIO(AppVault.read_bytes(path))).convert("RGBA")), size_hint=(1, 1), pos_hint={"x": 0, "y": 0}, fit_mode="contain"))
        if on_view:
            vb = CurvedButton(text="", bg_color=(0, 0, 0, 0), hover_color=(0, 0, 0, 0), border_color=None, size_hint=(1, 1), pos_hint={"x": 0, "y": 0})
            vb.bind(on_release=lambda *a: on_view(path, prompt)); wrap.add_widget(vb)
        self.add_widget(wrap)
        ft = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(34))
        pl = Label(text=prompt[:36] + ("..." if len(prompt) > 36 else ""), color=C_MUTED, font_size=sp(11), halign="left", valign="middle")
        pl.bind(size=lambda i, v: setattr(i, "text_size", v)); ft.add_widget(pl)
        dl = CurvedButton(text="Save PNG", icon_tex=VectorIcons.download(), bg_color=C_PILL, hover_color=C_HOVER, font_size=11, size_hint=(None, None), size=(dp(118), dp(32)))
        dl.bind(on_release=self._exp); ft.add_widget(dl); self.add_widget(ft)
    def _exp(self, *a):
        fn = f"blackout_{int(time.time())}.png"
        open(os.path.join(EXPORTS_DIR, fn), "wb").write(AppVault.read_bytes(self.path))
        if self.cb: self.cb(f"[EXPORTED] Saved {fn} to Blackout_Exports/")


# =====================================================================
# 9. MAIN DESKTOP APPLICATION
# =====================================================================
class BlackoutKivyApp(App):
    def build(self):
        self.title = "BLACKOUT // Carbon Black AI Studio"
        self.auth = AuthAndCloudManager()
        apply_theme(self.auth.data.get("theme", "Carbon Black"))
        self.current_user, self.base_url, self.server_online = None, self.auth.data.get("cached_server_url", ""), False
        self.search_q, self.attached_files = "", []
        self.show_archived = False
        self._startup_colab_launch_done = False
        self.colab = ColabAutoRunner(self._on_colab_status, self._refresh_av)
        self.sel_model, self.think_lvl, self.sel_res = "Qwen 2.5 7B", "Standard", "1040"
        self.neg_prompt = "blurry, low quality, deformed, watermark, text, bad anatomy, ugly"
        self.sessions, self.active_idx, self.sb_open = [], 0, True
        self.stage = FloatLayout()

        u, msg = self.auth.check_auto_login()
        self._enter_studio(u) if u else self._show_auth(msg)
        threading.Thread(target=self._bg_auto, daemon=True).start()
        threading.Thread(target=self._bg_keepalive, daemon=True).start()
        return self.stage

    def on_stop(self):
        self.colab.stop()
        if self.current_user:
            LocalChatStore.save(self.current_user["email"], self.sessions)
            if self.current_user.get("dev_mode") and self.current_user.get("redeemed_token"):
                self.auth.finalize_token_used(self.current_user["redeemed_token"], self.current_user)
        AppVault.lock_folder()

    def _refresh_av(self):
        Clock.schedule_once(lambda dt: setattr(self.av_btn.img, "texture", VectorIcons.avatar(self.current_user)) if hasattr(self, "av_btn") and self.current_user else None, 0)

    def _on_colab_status(self, txt: str):
        lower = txt.lower()
        if "could not" in lower or "error" in lower:
            pill_text = "GPU  •  ERROR"
        elif "opened minimized" in lower:
            pill_text = "GPU  •  OPENED"
        else:
            pill_text = "GPU  •  CONNECTING"
        Clock.schedule_once(
            lambda dt: (
                hasattr(self, "colab_pill") and self.colab_pill.set_text(pill_text),
                hasattr(self, "footer_lbl") and setattr(self.footer_lbl, "text", txt),
            ),
            0,
        )

    def _set_footer(self, txt: str):
        Clock.schedule_once(lambda dt: setattr(self.footer_lbl, "text", txt) if hasattr(self, "footer_lbl") else None, 0)

    def _inp(self, hint: str, pw=False):
        w = CurvedBox(bg_color=C_PILL, border_color=C_BORDER, radius=12, padding=[dp(12), dp(8)], size_hint_y=None, height=dp(42))
        ti = TextInput(hint_text=hint, password=pw, multiline=False, background_color=(0, 0, 0, 0), foreground_color=C_WHITE, hint_text_color=C_MUTED, cursor_color=C_WHITE, font_size=sp(13))
        w.ti = ti; w.add_widget(ti); return w

    # ---------------- AUTH & GOOGLE CHOOSER ----------------
    def _show_auth(self, notice=""):
        apply_theme(self.auth.data.get("theme", "Carbon Black"))
        self.stage.clear_widgets()
        anc = AnchorLayout(anchor_x="center", anchor_y="center")
        card = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER, radius=18, padding=[dp(34), dp(28)], spacing=dp(12), size_hint=(None, None), size=(dp(450), dp(510)))
        lb = AnchorLayout(size_hint_y=None, height=dp(64))
        lb.add_widget(KivyImage(texture=VectorIcons.logo(128), size_hint=(None, None), size=(dp(58), dp(58)), fit_mode="contain"))
        card.add_widget(lb)
        card.add_widget(Label(text="BLACKOUT AI", color=C_WHITE, font_size=sp(20), bold=True, size_hint_y=None, height=dp(26)))
        card.add_widget(Label(text="Encrypted Vault Active  •  Sign in to continue", color=C_MUTED, font_size=sp(11), size_hint_y=None, height=dp(18)))

        tabs = CurvedBox(orientation="horizontal", bg_color=C_PILL, border_color=C_BORDER, radius=12, size_hint_y=None, height=dp(38), padding=dp(3), spacing=dp(4))
        self.b_in = CurvedButton(text="SIGN IN", bg_color=C_ACCENT, hover_color=C_ACCENT, text_color=C_ACCENT_TXT, border_color=None, font_size=12)
        self.b_up = CurvedButton(text="CREATE ACCOUNT", bg_color=C_PILL, hover_color=C_HOVER, text_color=C_MUTED, border_color=None, font_size=12)
        self.b_in.bind(on_release=lambda *a: (self.b_in.set_palette(C_ACCENT, C_ACCENT, C_ACCENT_TXT), self.b_up.set_palette(C_PILL, C_HOVER, C_MUTED), self.b_sub.set_text("SEND 2FA CODE & CONTINUE")))
        self.b_up.bind(on_release=lambda *a: (self.b_up.set_palette(C_ACCENT, C_ACCENT, C_ACCENT_TXT), self.b_in.set_palette(C_PILL, C_HOVER, C_MUTED), self.b_sub.set_text("CREATE ACCOUNT & SEND 2FA CODE")))
        tabs.add_widget(self.b_in); tabs.add_widget(self.b_up); card.add_widget(tabs)

        self.in_em = self._inp("Email address")
        self.in_em.ti.text = self.auth.data.get("last_logged_in", "")
        self.in_pw = self._inp("Password (4+ chars)", pw=True); self.in_pw.ti.bind(on_text_validate=lambda *a: self._submit_auth())
        card.add_widget(self.in_em); card.add_widget(self.in_pw)

        tc = "#09090B" if C_ACCENT_TXT[0] < 0.5 else "#FFFFFF"
        self.b_sub = CurvedButton(text="SEND 2FA CODE & CONTINUE", right_icon_tex=VectorIcons.send_arrow(tc), bg_color=C_ACCENT, hover_color=C_SILVER, text_color=C_ACCENT_TXT, border_color=None, size_hint_y=None, height=dp(44))
        self.b_sub.bind(on_release=lambda *a: self._submit_auth()); card.add_widget(self.b_sub)

        bg = CurvedButton(text="Continue with Google", icon_tex=VectorIcons.google_g(64), bg_color=C_PILL, hover_color=C_HOVER, text_color=C_WHITE, size_hint_y=None, height=dp(44))
        bg.bind(on_release=lambda *a: self._google_click()); card.add_widget(bg)
        self.auth_msg = Label(text=notice, color=C_SILVER, font_size=sp(11), size_hint_y=None, height=dp(26)); card.add_widget(self.auth_msg)
        anc.add_widget(card); self.stage.add_widget(anc)

    def _submit_auth(self):
        ok, res = self.auth.validate_login(self.in_em.ti.text, self.in_pw.ti.text)
        if not ok: self.auth_msg.text = res; return
        self.auth_msg.text = f"Sending 6-digit code to {res}..."
        pw = self.in_pw.ti.text.strip()
        def _bg():
            otp, msg = self.auth.send_otp(res)
            self._p_otp, self._p_em, self._p_pw = otp, res, pw
            Clock.schedule_once(lambda dt: self._show_2fa(msg), 0)
        threading.Thread(target=_bg, daemon=True).start()

    def _show_2fa(self, msg: str):
        self.stage.clear_widgets(); anc = AnchorLayout(anchor_x="center", anchor_y="center")
        c = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER, radius=18, padding=[dp(34), dp(30)], spacing=dp(14), size_hint=(None, None), size=(dp(440), dp(340)))
        c.add_widget(Label(text="2FA EMAIL VERIFICATION", color=C_WHITE, font_size=sp(18), bold=True, size_hint_y=None, height=dp(28)))
        c.add_widget(Label(text=msg, color=C_MUTED, font_size=sp(11.5), size_hint_y=None, height=dp(22)))
        self.in_otp = self._inp("Enter 6-Digit Code"); self.in_otp.height = dp(46); self.in_otp.ti.bind(on_text_validate=lambda *a: self._verify_otp()); c.add_widget(self.in_otp)
        tc = "#09090B" if C_ACCENT_TXT[0] < 0.5 else "#FFFFFF"
        bv = CurvedButton(text="VERIFY & LAUNCH", right_icon_tex=VectorIcons.send_arrow(tc), bg_color=C_ACCENT, hover_color=C_SILVER, text_color=C_ACCENT_TXT, border_color=None, size_hint_y=None, height=dp(44))
        bv.bind(on_release=lambda *a: self._verify_otp()); c.add_widget(bv)
        bb = CurvedButton(text="Back", bg_color=C_PILL, hover_color=C_HOVER, text_color=C_MUTED, size_hint_y=None, height=dp(38))
        bb.bind(on_release=lambda *a: self._show_auth()); c.add_widget(bb)
        self.otp_err = Label(text="", color=C_SILVER, font_size=sp(11), size_hint_y=None, height=dp(22)); c.add_widget(self.otp_err)
        anc.add_widget(c); self.stage.add_widget(anc)

    def _verify_otp(self):
        if getattr(self, "_p_otp", None) and self.in_otp.ti.text.strip() == self._p_otp:
            self._enter_studio(self.auth.finalize_login(self._p_em, getattr(self, "_p_pw", "")))
        else: self.otp_err.text = "Invalid 6-digit code."

    def _google_click(self):
        cid = self.auth.data["config"].get("google_client_id", "").strip()
        csec = self.auth.data["config"].get("google_client_secret", "").strip()
        if not cid:
            self._show_google_setup()
            return
        self.auth_msg.text = "Opening Google OAuth 2.0 sign-in..."
        GoogleOAuthLoopbackFlow.start(
            cid,
            csec,
            lambda em, nm: Clock.schedule_once(
                lambda dt: self._enter_studio(self.auth.finalize_login(em, name=nm)), 0
            ),
            lambda err: Clock.schedule_once(
                lambda dt: setattr(self.auth_msg, "text", err), 0
            ),
        )

    def _show_google_setup(self):
        m = ModalView(
            size_hint=(None, None), size=(dp(520), dp(330)), background="",
            background_color=(0, 0, 0, 0.68), auto_dismiss=True,
        )
        c = CurvedBox(
            orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER,
            radius=18, padding=dp(22), spacing=dp(10),
        )
        c.add_widget(Label(
            text="CONFIGURE GOOGLE OAUTH 2.0", color=C_WHITE, font_size=sp(15),
            bold=True, size_hint_y=None, height=dp(28),
        ))
        c.add_widget(Label(
            text="Create a Desktop app OAuth client in Google Cloud Console.",
            color=C_MUTED, font_size=sp(11), size_hint_y=None, height=dp(22),
        ))
        cid_in = self._inp("Google OAuth Client ID")
        cid_in.ti.text = self.auth.data["config"].get("google_client_id", "")
        c.add_widget(cid_in)
        secret_in = self._inp("Client secret (optional for Desktop app)")
        secret_in.ti.text = self.auth.data["config"].get("google_client_secret", "")
        c.add_widget(secret_in)
        c.add_widget(Label(
            text="Sign-in verifies Google's ID token, email, audience, expiry and request nonce.",
            color=C_MUTED, font_size=sp(10.5), size_hint_y=None, height=dp(30),
        ))
        br = BoxLayout(orientation="horizontal", spacing=dp(10), size_hint_y=None, height=dp(40))
        cancel = CurvedButton(text="Cancel", bg_color=C_PILL, hover_color=C_HOVER,
                              text_color=C_WHITE, border_color=None)
        cancel.bind(on_release=lambda *a: m.dismiss())
        save = CurvedButton(text="Save & Continue", bg_color=C_ACCENT, hover_color=C_SILVER,
                            text_color=C_ACCENT_TXT, border_color=None)
        def _save_google(*_):
            client_id = cid_in.ti.text.strip()
            if not client_id or not client_id.endswith(".apps.googleusercontent.com"):
                self.auth_msg.text = "Enter a valid Google OAuth Desktop Client ID."
                return
            self.auth.data["config"]["google_client_id"] = client_id
            self.auth.data["config"]["google_client_secret"] = secret_in.ti.text.strip()
            self.auth.save()
            m.dismiss()
            self._google_click()
        save.bind(on_release=_save_google)
        br.add_widget(cancel); br.add_widget(save); c.add_widget(br)
        m.add_widget(c); m.open()

    # ---------------- MAIN STUDIO WORKSPACE ----------------
    def _enter_studio(self, udict):
        apply_theme(self.auth.data.get("theme", "Carbon Black"))
        self.current_user = udict
        self.sessions = LocalChatStore.load(udict["email"]) or [{"id": int(time.time() * 1000), "title": "New chat", "items": []}]
        self.active_idx = 0
        self.stage.clear_widgets()
        row = BoxLayout(orientation="horizontal")

        # 1. SIDEBAR
        self.sidebar = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER, radius=[0, 18, 18, 0], size_hint=(None, 1), width=dp(275), padding=[dp(14), dp(18)], spacing=dp(8))
        st = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(38), spacing=dp(10))
        st.add_widget(KivyImage(texture=VectorIcons.logo(128), size_hint=(None, None), size=(dp(30), dp(30)), pos_hint={"center_y": 0.5}, fit_mode="contain"))
        bl = Label(text="Blackout", color=C_WHITE, font_size=sp(16), bold=True, halign="left", valign="middle"); bl.bind(size=lambda i, v: setattr(i, "text_size", v)); st.add_widget(bl)
        cb = IconActionBtn(VectorIcons.sidebar()); cb.bind(on_release=lambda *a: self.toggle_sb()); st.add_widget(cb); self.sidebar.add_widget(st)

        sb = CurvedBox(orientation="horizontal", bg_color=C_PILL, border_color=C_BORDER, radius=12, padding=[dp(10), dp(4)], spacing=dp(8), size_hint_y=None, height=dp(36))
        sb.add_widget(KivyImage(texture=VectorIcons.search(), size_hint=(None, None), size=(dp(16), dp(16)), pos_hint={"center_y": 0.5}))
        sti = TextInput(hint_text="Search chats...", multiline=False, background_color=(0, 0, 0, 0), foreground_color=C_WHITE, hint_text_color=C_MUTED, cursor_color=C_WHITE, font_size=sp(12.5))
        sti.bind(text=lambda i, v: (setattr(self, "search_q", v.strip().lower()), self._refresh_sb())); sb.add_widget(sti); self.sidebar.add_widget(sb)

        for lt, ic, fn in (("New chat", VectorIcons.new_chat(), lambda *a: self.new_chat()), ("Library", VectorIcons.library(), lambda *a: self.show_lib()), ("Images", VectorIcons.images(), lambda *a: self.show_gal()), ("Archived", VectorIcons.archive(), lambda *a: self.toggle_archived_view()), ("Settings", VectorIcons.gear(), lambda *a: self.open_settings())):
            b = CurvedButton(text=lt, icon_tex=ic, bg_color=C_SIDEBAR, hover_color=C_PILL, border_color=None, align_left=True, size_hint_y=None, height=dp(38))
            b.bind(on_release=fn); self.sidebar.add_widget(b)

        ha = Label(text="All Chats", color=C_MUTED, font_size=sp(11.5), bold=True, size_hint_y=None, height=dp(24), halign="left", valign="middle"); ha.bind(size=lambda i, v: setattr(i, "text_size", v)); self.chat_list_heading = ha; self.sidebar.add_widget(ha)
        hs = ScrollView(size_hint=(1, 1), bar_width=dp(3))
        self.hist_box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(4)); self.hist_box.bind(minimum_height=self.hist_box.setter("height"))
        hs.add_widget(self.hist_box); self.sidebar.add_widget(hs)

        vb = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(32), spacing=dp(4))
        self.vram_lbl = Label(text="GPU VRAM: 0.0 / 15.0 GB", color=C_MUTED, font_size=sp(10), halign="left"); self.vram_lbl.bind(size=lambda i, v: setattr(i, "text_size", v))
        self.vram_bar = ProgressBar(max=100, value=0, size_hint_y=None, height=dp(5))
        vb.add_widget(self.vram_lbl); vb.add_widget(self.vram_bar); self.sidebar.add_widget(vb)

        pc = CurvedBox(orientation="horizontal", bg_color=C_CARD, border_color=C_BORDER, radius=18, padding=[dp(10), dp(8)], spacing=dp(10), size_hint_y=None, height=dp(58))
        self.av_btn = IconActionBtn(VectorIcons.avatar(udict)); self.av_btn.size, self.av_btn.img.size = (dp(38), dp(38)), (dp(36), dp(36))
        self.av_btn.bind(on_release=lambda *a: self._pick_avatar()); pc.add_widget(self.av_btn)
        nc = BoxLayout(orientation="vertical", pos_hint={"center_y": 0.5})
        pn = Label(text=udict.get("name", "Blackout User"), color=C_WHITE, font_size=sp(13), bold=True, halign="left", valign="bottom"); pn.bind(size=lambda i, v: setattr(i, "text_size", v)); nc.add_widget(pn)
        self.tier_lbl = Label(text="Pro", color=C_MUTED, font_size=sp(11), halign="left", valign="top"); self.tier_lbl.bind(size=lambda i, v: setattr(i, "text_size", v)); nc.add_widget(self.tier_lbl); pc.add_widget(nc)
        gb = IconActionBtn(VectorIcons.gear()); gb.bind(on_release=lambda *a: self.open_settings()); pc.add_widget(gb)
        self.sidebar.add_widget(pc); row.add_widget(self.sidebar)

        # 2. CHATGPT-LIKE WORKSPACE HEADER
        rt = BoxLayout(orientation="vertical", padding=[dp(28), dp(14)], spacing=dp(12))
        tb = BoxLayout(orientation="horizontal", padding=[dp(4), dp(2)], spacing=dp(10), size_hint_y=None, height=dp(44))
        self.btn_osb = IconActionBtn(VectorIcons.sidebar())
        self.btn_osb.size, self.btn_osb.opacity = (dp(0), dp(34)), 0
        self.btn_osb.bind(on_release=lambda *a: self.toggle_sb())
        tb.add_widget(self.btn_osb)

        head_title = Label(text="Blackout AI", color=C_WHITE, font_size=sp(16), bold=True,
                           halign="left", valign="middle", size_hint_x=None, width=dp(150))
        head_title.bind(size=lambda i, v: setattr(i, "text_size", v))
        tb.add_widget(head_title)
        tb.add_widget(BoxLayout())

        self.colab_pill = CurvedButton(text="GPU  •  CHECKING", icon_tex=VectorIcons.bolt(C_ICON_HEX),
                                       bg_color=C_PILL, hover_color=C_HOVER, text_color=C_SILVER,
                                       font_size=10.5, size_hint=(None, None), size=(dp(142), dp(32)))
        self.colab_pill.bind(on_release=lambda *a: self.open_colab_settings())
        tb.add_widget(self.colab_pill)

        self.model_btn = CurvedButton(text=f"{self.sel_model}  ▾", bg_color=C_PILL, hover_color=C_HOVER,
                                      text_color=C_SILVER, border_color=None, radius=16, font_size=11.5,
                                      size_hint=(None, None), size=(dp(146), dp(32)))
        self.model_btn.bind(on_release=lambda *a: self.open_model_picker())
        tb.add_widget(self.model_btn)

        self.summarize_btn = IconActionBtn(VectorIcons.summarize())
        self.summarize_btn.bind(on_release=lambda *a: (self.summarize_btn.flash(), self.summarize_chat()))
        tb.add_widget(self.summarize_btn)
        self.share_btn = IconActionBtn(VectorIcons.share())
        self.share_btn.bind(on_release=lambda *a: (self.share_btn.flash(), self._share_chat(self.active_idx)))
        tb.add_widget(self.share_btn)
        self.chat_menu_btn = IconActionBtn(VectorIcons.dots())
        self.chat_menu_btn.bind(on_release=lambda *a: self.open_chat_menu(self.active_idx, self.chat_menu_btn))
        tb.add_widget(self.chat_menu_btn)
        rt.add_widget(tb)

        self.url_in = self._inp("Paste your Colab / Cloudflare server URL")
        self.url_in.size_hint_x, self.url_in.height = 1, dp(34)
        if self.base_url:
            self.url_in.ti.text = self.base_url
        self.url_in.ti.bind(on_text_validate=lambda i: self._set_url(i.text))

        self.chat_scroll = ScrollView(size_hint=(1, 1), bar_width=dp(4), scroll_type=["bars", "content"])
        self.chat_stream = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(16), padding=[dp(10), dp(16)])
        self.chat_stream.bind(minimum_height=self.chat_stream.setter("height"))
        self.chat_scroll.add_widget(self.chat_stream)
        rt.add_widget(self.chat_scroll)

        # 3. Centered ChatGPT-style composer
        composer_slot = AnchorLayout(anchor_x="center", size_hint_y=None, height=dp(58))
        self.input_card = CurvedBox(orientation="vertical", bg_color=C_CARD, border_color=C_BORDER,
                                    radius=28, padding=[dp(14), dp(9)], spacing=dp(8),
                                    size_hint=(0.92, None), height=dp(58))
        self.input_card.bind(height=lambda _i, h: setattr(composer_slot, "height", h))
        self.att_scroll = ScrollView(size_hint=(1, None), height=dp(0), opacity=0, do_scroll_x=True, do_scroll_y=False, bar_width=dp(0))
        self.att_strip = BoxLayout(orientation="horizontal", size_hint=(None, None), height=dp(86), spacing=dp(10)); self.att_strip.bind(minimum_width=self.att_strip.setter("width"))
        self.att_scroll.add_widget(self.att_strip); self.input_card.add_widget(self.att_scroll)

        prow = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(40), spacing=dp(8))
        ba = CircleIconBtn(VectorIcons.plus(C_ICON_HEX), (0, 0, 0, 0), C_PILL, 36, 20); ba.bind(on_release=lambda *a: self._attach_files()); prow.add_widget(ba)
        self.prompt_ti = TextInput(hint_text="Ask Blackout AI...", multiline=False, background_color=(0, 0, 0, 0), foreground_color=C_WHITE, hint_text_color=C_MUTED, cursor_color=C_WHITE, font_size=sp(14.5), padding=[dp(4), dp(9), dp(6), dp(6)], size_hint_y=None, height=dp(38))
        self.prompt_ti.bind(on_text_validate=lambda *a: self.send_msg(False)); prow.add_widget(self.prompt_ti)
        bi = CircleIconBtn(VectorIcons.images(C_ICON_HEX), (0, 0, 0, 0), C_PILL, 36, 19); bi.bind(on_release=lambda *a: self.send_msg(True)); prow.add_widget(bi)
        bs = CircleIconBtn(VectorIcons.up_arrow("#FFFFFF"), get_color_from_hex("#2563EB"), get_color_from_hex("#3B82F6"), 38, 19); bs.bind(on_release=lambda *a: self.send_msg(False)); prow.add_widget(bs)
        self.input_card.add_widget(prow)
        composer_slot.add_widget(self.input_card)
        rt.add_widget(composer_slot)

        self.footer_lbl = Label(text="Blackout AI can make mistakes. Check important information.", color=C_MUTED, font_size=sp(10), halign="center", valign="middle", size_hint_y=None, height=dp(18))
        self.footer_lbl.bind(size=lambda i, v: setattr(i, "text_size", v)); rt.add_widget(self.footer_lbl)

        row.add_widget(rt); self.stage.add_widget(row)
        self._apply_tier(); self._refresh_sb(); self._render_sess()
        Clock.schedule_once(lambda dt: self._auto_check_colab(), 1.0)

    # ---------------- ATTACHMENTS & VIEWER ----------------
    def _attach_files(self):
        try:
            import tkinter as tk; from tkinter import filedialog
            r = tk.Tk(); r.withdraw()
            paths = filedialog.askopenfilenames(title="Attach Images or Files", filetypes=[("Images & Code", "*.png;*.jpg;*.jpeg;*.webp;*.py;*.txt;*.json;*.md;*.js;*.html;*.css"), ("All Files", "*.*")])
            r.destroy()
            for p in paths or []:
                is_img = os.path.splitext(p)[1].lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
                if is_img:
                    raw_bytes = Path(p).read_bytes()
                    if len(raw_bytes) > 8 * 1024 * 1024:
                        self._set_footer(f"[ATTACH] {os.path.basename(p)} exceeds the 8 MB image limit.")
                        continue
                    content = "[Attached Image]"
                    encoded = base64.b64encode(raw_bytes).decode("ascii")
                    self.attached_files.append({"name": os.path.basename(p), "path": p, "is_image": True, "content": content, "b64": encoded})
                else:
                    content = open(p, "r", encoding="utf-8", errors="ignore").read(12000)
                    self.attached_files.append({"name": os.path.basename(p), "path": p, "is_image": False, "content": content})
            self._refresh_att()
        except Exception as e: self._set_footer(f"[ATTACH ERROR] {e}")

    def _refresh_att(self):
        self.att_strip.clear_widgets()
        for a in self.attached_files: self.att_strip.add_widget(AttachmentPreviewTile(a, self._rm_att, self._view_att))
        Animation.cancel_all(self.att_scroll); Animation.cancel_all(self.input_card)
        h_s, op_s, h_c = (dp(88), 1.0, dp(156)) if self.attached_files else (dp(0), 0.0, dp(58))
        Animation(height=h_s, opacity=op_s, d=0.18, t="out_cubic").start(self.att_scroll)
        Animation(height=h_c, d=0.18, t="out_cubic").start(self.input_card)

    def _rm_att(self, att: dict):
        if att in self.attached_files: self.attached_files.remove(att); self._refresh_att(); self._set_footer(f"[REMOVED] {att.get('name', 'file')}")

    def _view_att(self, att: dict):
        if att.get("is_image") and os.path.exists(att.get("path", "")): self.open_viewer(att["path"], att.get("name", "Preview"), encrypted=False)
        else: self._set_footer(f"[FILE] {att.get('name', '')}")

    def open_viewer(self, path: str, title: str = "Preview", encrypted=True):
        m = ModalView(size_hint=(0.76, 0.80), background="", background_color=(0, 0, 0, 0.82), auto_dismiss=True)
        c = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER, radius=20, padding=dp(16), spacing=dp(10))
        hdr = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(36))
        tl = Label(text=title, color=C_WHITE, font_size=sp(14), bold=True, halign="left", valign="middle"); tl.bind(size=lambda i, v: setattr(i, "text_size", v)); hdr.add_widget(tl)
        bx = CircleIconBtn(VectorIcons.close_x("#FFFFFF"), C_PILL, C_HOVER, 32, 16); bx.bind(on_release=lambda *a: m.dismiss()); hdr.add_widget(bx); c.add_widget(hdr)
        raw = AppVault.read_bytes(path) if encrypted else open(path, "rb").read()
        c.add_widget(KivyImage(texture=VectorIcons.tex(PILImage.open(BytesIO(raw)).convert("RGBA")), size_hint=(1, 1), fit_mode="contain"))
        m.add_widget(c); m.open()

    # ---------------- POPOVERS & SETTINGS ----------------
    def open_model_picker(self):
        m = ModalView(size_hint=(None, None), size=(dp(285), dp(355)), background="", background_color=(0, 0, 0, 0.35), auto_dismiss=True, pos_hint={"right": 0.96, "y": 0.14})
        c = CurvedBox(orientation="vertical", bg_color=C_CARD, border_color=C_BORDER, radius=18, padding=[dp(12), dp(14)], spacing=dp(6))
        dev = bool(self.current_user and self.current_user.get("dev_mode"))
        for mo in MODEL_CATALOG:
            lk, sel = (mo["dev_only"] and not dev), (self.sel_model == mo["title"])
            rb = CurvedBox(orientation="horizontal", bg_color=C_PILL if sel else C_CARD, border_color=None, radius=12, padding=[dp(10), dp(6)], spacing=dp(10), size_hint_y=None, height=dp(56))
            chk = AnchorLayout(size_hint=(None, 1), width=dp(24))
            if sel: chk.add_widget(KivyImage(texture=VectorIcons.check(C_ICON_HEX), size_hint=(None, None), size=(dp(18), dp(18))))
            rb.add_widget(chk); tc = BoxLayout(orientation="vertical")
            l1 = Label(text=mo["title"] + ("  [Dev]" if lk else ""), color=C_WHITE if not lk else C_MUTED, font_size=sp(13.5), bold=True, halign="left", valign="bottom"); l1.bind(size=lambda i, v: setattr(i, "text_size", v))
            l2 = Label(text=mo["subtitle"], color=C_MUTED, font_size=sp(11.5), halign="left", valign="top"); l2.bind(size=lambda i, v: setattr(i, "text_size", v))
            tc.add_widget(l1); tc.add_widget(l2); rb.add_widget(tc)
            cw = AnchorLayout(size_hint_y=None, height=dp(56)); cw.add_widget(rb)
            hb = CurvedButton(text="", bg_color=(0, 0, 0, 0), hover_color=(1, 1, 1, 0.06), border_color=None, radius=12)
            def _sel(inst, item=mo, locked=lk):
                m.dismiss()
                if locked: self._set_footer("[LOCKED] Redeem Dev Token first!"); self.open_dev_modal(); return
                self.sel_model = item["title"]; self.model_btn.set_text(f"{item['title']}  ▾")
                if self.base_url: threading.Thread(target=lambda: requests.post(f"{self.base_url}/switch-model", headers=self._server_headers(), json={"model_key": item["key"]}, timeout=12), daemon=True).start()
            hb.bind(on_release=_sel); cw.add_widget(hb); c.add_widget(cw)
        c.add_widget(CurvedBox(bg_color=C_BORDER, radius=1, size_hint_y=None, height=dp(1)))
        tb = CurvedButton(text=f"Thinking: {self.think_lvl}   ▸", bg_color=C_CARD, hover_color=C_PILL, text_color=C_WHITE, border_color=None, radius=10, font_size=12.5, align_left=True, size_hint_y=None, height=dp(42))
        tb.bind(on_release=lambda *a: (setattr(self, "think_lvl", ["Standard", "Deep", "Maximum"][(["Standard", "Deep", "Maximum"].index(self.think_lvl) + 1) % 3]), tb.set_text(f"Thinking: {self.think_lvl}   ▸")))
        c.add_widget(tb); m.add_widget(c); m.open()

    def open_settings(self):
        m = ModalView(size_hint=(None, 1), width=dp(335), background="", background_color=(0, 0, 0, 0.5), auto_dismiss=True, pos_hint={"right": 1, "top": 1})
        c = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER, radius=[20, 0, 0, 20], padding=[dp(16), dp(22)], spacing=dp(8))
        sc = ScrollView(size_hint=(1, 1), bar_width=dp(3)); menu = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(4)); menu.bind(minimum_height=menu.setter("height"))
        def hdr(t): l = Label(text=t, color=C_MUTED, font_size=sp(12), bold=True, halign="left", valign="middle", size_hint_y=None, height=dp(30)); l.bind(size=lambda i, v: setattr(i, "text_size", (v[0] - dp(16), v[1]))); menu.add_widget(l)
        def row(t, ic, fn): b = CurvedButton(text=t, icon_tex=ic, bg_color=C_SIDEBAR, hover_color=C_PILL, text_color=C_WHITE, border_color=None, radius=10, font_size=13, bold=False, align_left=True, size_hint_y=None, height=dp(40)); b.bind(on_release=fn); menu.add_widget(b)
        dev = bool(self.current_user and self.current_user.get("dev_mode"))
        row("Tier: Dev Unrestricted" if dev else "Redeem Dev Token", VectorIcons.clock(), lambda *a: (m.dismiss(), self.open_dev_modal()))
        hdr("Preferences")
        row("Personal Intelligence", VectorIcons.sparkle(), lambda *a: (m.dismiss(), self._show_mems()))
        row("Code Library", VectorIcons.library(), lambda *a: (m.dismiss(), self.show_lib()))
        row("Change Avatar", VectorIcons.images(), lambda *a: (m.dismiss(), self._pick_avatar()))
        row(f"Theme ({self.auth.data.get('theme')})   ▸", VectorIcons.gear(), lambda *a: (m.dismiss(), self.open_theme_modal()))
        row(f"Image Res ({self.sel_res}p HD)", VectorIcons.gear(), lambda *a: (m.dismiss(), self.open_theme_modal()))
        hdr("Vault & Privacy")
        row("Vault: Encrypted & Locked", VectorIcons.check(), lambda *a: (m.dismiss(), self._set_footer("[VAULT] .Blackout_Vault is encrypted & locked to this app")))
        row("Copy Tunnel URL", VectorIcons.copy(), lambda *a: (m.dismiss(), pyperclip.copy(self.base_url or ""), self._set_footer("[COPIED] Tunnel URL copied")))
        row("Open Exports Folder", VectorIcons.download(), lambda *a: (m.dismiss(), os.startfile(EXPORTS_DIR) if hasattr(os, "startfile") else None))
        hdr("Account")
        row("Clear All Saved Chats", VectorIcons.close_x(), lambda *a: (m.dismiss(), self._clear_chats()))
        row("Log Out", VectorIcons.close_x(), lambda *a: (m.dismiss(), self.logout()))
        sc.add_widget(menu); c.add_widget(sc); m.add_widget(c); m.open()

    def open_theme_modal(self):
        m = ModalView(size_hint=(None, None), size=(dp(560), dp(330)), background="", background_color=(0, 0, 0, 0.65), auto_dismiss=True)
        c = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER, radius=18, padding=dp(24), spacing=dp(14))
        c.add_widget(Label(text="THEME & IMAGE RESOLUTION", color=C_WHITE, font_size=sp(15), bold=True, size_hint_y=None, height=dp(28)))
        tr, cur = BoxLayout(orientation="horizontal", spacing=dp(8), size_hint_y=None, height=dp(40)), self.auth.data.get("theme", "Carbon Black")
        for tn in THEMES:
            b = CurvedButton(text=tn, bg_color=C_ACCENT if tn == cur else C_PILL, hover_color=C_HOVER, text_color=C_ACCENT_TXT if tn == cur else C_WHITE, font_size=11)
            b.bind(on_release=lambda i, tc=tn: (self.auth.data.__setitem__("theme", tc), self.auth.save(), m.dismiss(), self._enter_studio(self.current_user))); tr.add_widget(b)
        c.add_widget(tr)
        rr = BoxLayout(orientation="horizontal", spacing=dp(8), size_hint_y=None, height=dp(40))
        for rv in ("1040", "1024", "768", "512"):
            rb = CurvedButton(text=f"{rv}p", bg_color=C_ACCENT if self.sel_res == rv else C_PILL, hover_color=C_HOVER, text_color=C_ACCENT_TXT if self.sel_res == rv else C_WHITE, font_size=11)
            rb.bind(on_release=lambda i, rc=rv: (setattr(self, "sel_res", rc), self._set_footer(f"[RES] Set to {rc}p HD"), m.dismiss())); rr.add_widget(rb)
        c.add_widget(rr); m.add_widget(c); m.open()

    def open_dev_modal(self):
        m = ModalView(size_hint=(None, None), size=(dp(520), dp(270)), background="", background_color=(0, 0, 0, 0.65), auto_dismiss=True)
        c = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER, radius=18, padding=dp(24), spacing=dp(12))
        c.add_widget(Label(text="REDEEM DEV TOKEN", color=C_WHITE, font_size=sp(15), bold=True, size_hint_y=None, height=dp(26)))
        ti = self._inp("Paste Dev Token..."); c.add_widget(ti)
        br = BoxLayout(orientation="horizontal", spacing=dp(10), size_hint_y=None, height=dp(42))
        b1 = CurvedButton(text="UNLOCK (:using)", bg_color=C_ACCENT, hover_color=C_SILVER, text_color=C_ACCENT_TXT, border_color=None)
        b2 = CurvedButton(text="END (:used)", bg_color=C_PILL, hover_color=C_HOVER, text_color=C_WHITE)
        def _red(*a):
            ok, msg = self.auth.redeem_token(ti.ti.text); self._set_footer(msg)
            if ok and self.current_user:
                self.current_user["dev_mode"], self.current_user["redeemed_token"] = True, re.sub(r"^\d+\.\s*", "", ti.ti.text.strip()).split(":", 1)[0].strip()
                self.auth.data["users"][self.current_user["email"]] = self.current_user; self.auth.sync_to_github(); self._apply_tier()
            m.dismiss()
        b1.bind(on_release=_red)
        b2.bind(on_release=lambda *a: (self.current_user and self.current_user.get("dev_mode") and self.auth.finalize_token_used(self.current_user.get("redeemed_token", ""), self.current_user), self._apply_tier(), m.dismiss()))
        br.add_widget(b1); br.add_widget(b2); c.add_widget(br); m.add_widget(c); m.open()

    def _pick_avatar(self):
        try:
            import tkinter as tk; from tkinter import filedialog
            r = tk.Tk(); r.withdraw(); p = filedialog.askopenfilename(title="Choose Profile Photo", filetypes=[("Images", "*.png;*.jpg;*.jpeg;*.webp")]); r.destroy()
            if p and self.current_user:
                buf = BytesIO(); PILImage.open(p).convert("RGBA").save(buf, format="PNG")
                AppVault.write_bytes(os.path.join(AVATARS_DIR, f"{hashlib.md5(self.current_user['email'].strip().lower().encode()).hexdigest()}.bimg"), buf.getvalue())
                self._refresh_av()
        except Exception: pass

    def _apply_tier(self):
        dev = bool(self.current_user and self.current_user.get("dev_mode"))
        self.tier_lbl.text = "Dev Active" if dev else "Pro"
        if not dev and self.sel_model in ("DeepSeek-R1 7B", "Qwen 2.5 14B"):
            self.sel_model = "Qwen 2.5 7B"
            if hasattr(self, "model_btn"): self.model_btn.set_text(f"{self.sel_model}  ▾")

    def _server_headers(self) -> dict:
        token = (self.auth.data.get("config", {}).get("server_token") or
                 os.getenv("BLACKOUT_SERVER_TOKEN", "")).strip()
        return {"X-Blackout-Token": token} if token else {}

    def _has_server_token(self) -> bool:
        return bool(self._server_headers().get("X-Blackout-Token"))

    # ---------------- COLAB SYNC & HEARTBEAT ----------------
    def _set_url(self, u: str):
        c = u.strip().rstrip("/")
        if c.startswith("http"): self.base_url = c; self.auth.data["cached_server_url"] = c; self.auth.save(); self._set_footer(f"[LINKED] {c}")

    def launch_colab(self):
        if self.current_user: self.colab.start(self.current_user.get("email", HARDCODED_CONFIG["smtp_email"]))

    def open_colab_settings(self):
        """Show connection controls without keeping technical URL fields in the chat header."""
        m = ModalView(size_hint=(None, None), size=(dp(540), dp(330)), background="",
                      background_color=(0, 0, 0, 0.65), auto_dismiss=True)
        c = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER,
                      radius=18, padding=[dp(22), dp(18)], spacing=dp(12))
        c.add_widget(Label(text="GPU SERVER CONNECTION", color=C_WHITE, font_size=sp(14), bold=True,
                           size_hint_y=None, height=dp(24)))
        url_field = self._inp("Paste your Colab / Cloudflare server URL")
        url_field.size_hint_x, url_field.height = 1, dp(42)
        url_field.ti.text = self.base_url or self.url_in.ti.text
        c.add_widget(url_field)
        token_field = self._inp("Server access token (same as Colab Secret)", pw=True)
        token_field.size_hint_x, token_field.height = 1, dp(42)
        token_field.ti.text = self.auth.data.get("config", {}).get("server_token", "")
        c.add_widget(token_field)
        note = Label(text="Use the same BLACKOUT_SERVER_TOKEN in this field and in Colab Secrets. Chrome opens minimized; restore it and run the notebook.",
                     color=C_MUTED, font_size=sp(10), halign="left", valign="middle",
                     size_hint_y=None, height=dp(42))
        note.bind(size=lambda i, v: setattr(i, "text_size", v))
        c.add_widget(note)
        br = BoxLayout(orientation="horizontal", spacing=dp(10), size_hint_y=None, height=dp(38))
        cancel = CurvedButton(text="Close", bg_color=C_PILL, hover_color=C_HOVER, text_color=C_SILVER)
        cancel.bind(on_release=lambda *_: m.dismiss())
        save = CurvedButton(text="Save URL", bg_color=C_PILL, hover_color=C_HOVER, text_color=C_WHITE)
        def _save(*_):
            self.url_in.ti.text = url_field.ti.text
            self._set_url(url_field.ti.text)
            self.auth.data.setdefault("config", {})["server_token"] = token_field.ti.text.strip()
            self.auth.save()
            m.dismiss()
        save.bind(on_release=_save)
        launch = CurvedButton(text="Open Colab", bg_color=C_ACCENT, hover_color=C_SILVER,
                              text_color=C_ACCENT_TXT, border_color=None)
        def _launch(*_):
            self.url_in.ti.text = url_field.ti.text
            self._set_url(url_field.ti.text)
            self.auth.data.setdefault("config", {})["server_token"] = token_field.ti.text.strip()
            self.auth.save()
            m.dismiss()
            self.launch_colab()
        launch.bind(on_release=_launch)
        br.add_widget(cancel); br.add_widget(save); br.add_widget(launch)
        c.add_widget(br); m.add_widget(c); m.open()

    def _auto_check_colab(self):
        """One startup-only Colab check/launch. The browser opens minimized; monitor never relaunches it."""
        if self._startup_colab_launch_done or not self.current_user:
            return
        self._startup_colab_launch_done = True
        def _bg():
            if self.base_url and self._ping(self.base_url):
                return
            u = self.auth.fetch_colab_url()
            if u and self._ping(u):
                self.base_url = u
                Clock.schedule_once(
                    lambda dt: setattr(self.url_in.ti, "text", u) if hasattr(self, "url_in") else None, 0
                )
                return
            # Exactly one automatic launch on the first workspace start.
            Clock.schedule_once(lambda dt: self.launch_colab(), 0.4)
        threading.Thread(target=_bg, daemon=True).start()

    def _bg_auto(self):
        # Poll status only. Never auto-open Colab after a later disconnect.
        while True:
            if self.current_user:
                ok = self._ping(self.base_url) if self.base_url else False
                if not ok:
                    u = self.auth.fetch_colab_url()
                    if u and u != self.base_url:
                        self.base_url = u; Clock.schedule_once(lambda dt, x=u: setattr(self.url_in.ti, "text", x) if hasattr(self, "url_in") else None, 0)
                        ok = self._ping(u)
                if not ok and not self.colab.running:
                    self.server_online = False
                    Clock.schedule_once(lambda dt: self.colab_pill.set_text("GPU  •  OFFLINE") if hasattr(self, "colab_pill") else None, 0)
            time.sleep(3.5)

    def _bg_keepalive(self):
        while True:
            time.sleep(45)
            if self.current_user and self.base_url and self.server_online:
                try:
                    r = requests.get(f"{self.base_url}/keepalive", headers=self._server_headers(), timeout=6)
                    if r.status_code == 200: self._set_footer(f"[KEEP-ALIVE {time.strftime('%H:%M')}] {r.json().get('gpu_name', 'GPU')}  •  Vault Encrypted")
                except Exception: pass

    def _ping(self, url: str) -> bool:
        try:
            r = requests.get(f"{url}/state", headers=self._server_headers(), timeout=3.5)
            if r.status_code == 200:
                d = r.json(); used, tot, gn, st = d["vram"]["used"], d["vram"]["total"], d.get("gpu_name", "GPU"), d.get("status", "Ready").upper()
                self.server_online = True
                def _u(dt):
                    if hasattr(self, "vram_lbl"):
                        self.vram_lbl.text = f"{gn[:12]} VRAM: {used} / {tot} GB"
                        Animation(value=min(100, (used / max(1.0, tot)) * 100), d=0.35).start(self.vram_bar)
                        self.colab_pill.set_text(f"GPU  •  {'T4' if 'T4' in gn else gn[:6]}  {st[:7]}")
                Clock.schedule_once(_u, 0); return True
        except Exception: pass
        return False

    def toggle_sb(self):
        ws, osb, wb, ob = (dp(0), 0, dp(36), 1) if self.sb_open else (dp(275), 1, dp(0), 0)
        Animation(width=ws, opacity=osb, d=0.25, t="out_expo").start(self.sidebar)
        Animation(width=wb, opacity=ob, d=0.25, t="out_expo").start(self.btn_osb)
        self.sb_open = not self.sb_open

    # ---------------- CHATS, 3-DOTS MENU & STREAMING ----------------
    def new_chat(self):
        self.show_archived = False
        self.sessions.insert(0, {"id": int(time.time() * 1000), "title": "New chat", "items": [], "updated_at": time.time()}); self.active_idx = 0
        if self.current_user: LocalChatStore.save(self.current_user["email"], self.sessions)
        self._refresh_sb(); self._render_sess()

    def _clear_chats(self):
        self.show_archived = False
        self.sessions, self.active_idx = [{"id": int(time.time() * 1000), "title": "New chat", "items": [], "updated_at": time.time()}], 0
        if self.current_user: LocalChatStore.save(self.current_user["email"], self.sessions)
        self._refresh_sb(); self._render_sess()

    def _save_sessions(self):
        if self.current_user:
            LocalChatStore.save(self.current_user["email"], self.sessions)

    def _visible_chat_indices(self):
        return [i for i, s in enumerate(self.sessions)
                if bool(s.get("archived", False)) == bool(self.show_archived)]

    def _refresh_sb(self):
        self.hist_box.clear_widgets()
        q = self.search_q
        visible = [(i, s) for i, s in enumerate(self.sessions)
                   if bool(s.get("archived", False)) == bool(self.show_archived)]
        visible.sort(key=lambda pair: (not bool(pair[1].get("pinned")), -float(pair[1].get("updated_at", 0))))
        for i, s in visible[:40]:
            t = s.get("title", "New chat")
            if s.get("project"):
                t = f"{s['project']}  /  {t}"
            if q and not (q in t.lower() or any(q in it.get("content", "").lower() for it in s.get("items", []))):
                continue
            self.hist_box.add_widget(SidebarChatRow(
                t, i == self.active_idx,
                lambda idx=i: (setattr(self, "active_idx", idx), self._refresh_sb(), self._render_sess()),
                lambda b, idx=i: self.open_chat_menu(idx, b),
            ))
        if hasattr(self, "chat_list_heading"):
            self.chat_list_heading.text = "Archived Chats" if self.show_archived else "All Chats"

    def toggle_archived_view(self):
        self.show_archived = not self.show_archived
        visible = self._visible_chat_indices()
        if visible and self.active_idx not in visible:
            self.active_idx = visible[0]
        self._refresh_sb()
        self._render_sess()
        self._set_footer("[CHATS] Showing archived chats." if self.show_archived else "[CHATS] Showing all chats.")

    def open_chat_menu(self, idx: int, anchor=None):
        if not self.sessions or idx < 0 or idx >= len(self.sessions):
            return
        s = self.sessions[idx]
        archived = bool(s.get("archived"))
        pinned = bool(s.get("pinned"))
        locked = bool(s.get("locked"))
        m = ModalView(
            size_hint=(None, None), size=(dp(238), dp(316)), background="",
            background_color=(0, 0, 0, 0.26), auto_dismiss=True,
            pos_hint={"right": 0.985, "top": 0.93},
        )
        c = CurvedBox(orientation="vertical", bg_color=C_CARD, border_color=C_BORDER,
                      radius=16, padding=dp(7), spacing=dp(2))
        items = [
            ("Unpin" if pinned else "Pin", VectorIcons.pin(), C_WHITE, C_PILL,
             lambda: self._toggle_chat_flag(idx, "pinned")),
            ("Rename", VectorIcons.rename(), C_WHITE, C_PILL,
             lambda: self._rename_chat(idx)),
            ("Share", VectorIcons.share(), C_WHITE, C_PILL,
             lambda: self._share_chat(idx)),
            ("Unlock" if locked else "Lock", VectorIcons.lock(), C_WHITE, C_PILL,
             lambda: self._toggle_chat_flag(idx, "locked")),
            ("Move to project", VectorIcons.folder(), C_WHITE, C_PILL,
             lambda: self._move_chat_to_project(idx)),
            ("Unarchive" if archived else "Archive", VectorIcons.archive(), C_WHITE, C_PILL,
             lambda: self._toggle_chat_archive(idx)),
            ("Delete", VectorIcons.trash(), get_color_from_hex("#F87171"), get_color_from_hex("#3A1D24"),
             lambda: self._del_chat(idx)),
        ]
        for txt, ic, col, hv, fn in items:
            b = CurvedButton(text=txt, icon_tex=ic, bg_color=C_CARD, hover_color=hv,
                             text_color=col, border_color=None, radius=10,
                             font_size=sp(12.5), bold=False, align_left=True,
                             size_hint_y=None, height=dp(41))
            def _run(_btn, callback=fn):
                m.dismiss()
                callback()
            b.bind(on_release=_run)
            c.add_widget(b)
        m.add_widget(c)
        m.open()

    def _toggle_chat_flag(self, idx: int, flag: str):
        if idx < 0 or idx >= len(self.sessions):
            return
        s = self.sessions[idx]
        s[flag] = not bool(s.get(flag, False))
        self._save_sessions()
        self._refresh_sb()
        state = "enabled" if s[flag] else "disabled"
        self._set_footer(f"[{flag.upper()}] {state} for this chat.")

    def _toggle_chat_archive(self, idx: int):
        if idx < 0 or idx >= len(self.sessions):
            return
        s = self.sessions[idx]
        if s.get("locked"):
            self._set_footer("[LOCKED] Unlock this chat before archiving it.")
            return
        s["archived"] = not bool(s.get("archived", False))
        self._save_sessions()
        self.show_archived = bool(s["archived"])
        visible = self._visible_chat_indices()
        if visible:
            self.active_idx = visible[0]
        self._refresh_sb()
        self._render_sess()
        self._set_footer("[ARCHIVED] Chat moved to Archived." if s["archived"] else "[ARCHIVE] Chat restored to All Chats.")

    def _move_chat_to_project(self, idx: int):
        if idx < 0 or idx >= len(self.sessions):
            return
        s = self.sessions[idx]
        if s.get("locked"):
            self._set_footer("[LOCKED] Unlock this chat before moving it.")
            return
        m = ModalView(size_hint=(None, None), size=(dp(420), dp(195)), background="",
                      background_color=(0, 0, 0, 0.62), auto_dismiss=True)
        c = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER,
                      radius=18, padding=dp(20), spacing=dp(10))
        c.add_widget(Label(text="MOVE CHAT TO PROJECT", color=C_WHITE, font_size=sp(14),
                           bold=True, size_hint_y=None, height=dp(24)))
        field = self._inp("Project name (leave blank to remove project)")
        field.ti.text = s.get("project", "")
        c.add_widget(field)
        row = BoxLayout(orientation="horizontal", spacing=dp(10), size_hint_y=None, height=dp(38))
        cancel = CurvedButton(text="Cancel", bg_color=C_PILL, hover_color=C_HOVER)
        save = CurvedButton(text="Save", bg_color=C_ACCENT, hover_color=C_SILVER,
                            text_color=C_ACCENT_TXT, border_color=None)
        cancel.bind(on_release=lambda *_: m.dismiss())
        def _save(*_):
            s["project"] = field.ti.text.strip()
            self._save_sessions(); self._refresh_sb(); m.dismiss()
            self._set_footer("[PROJECT] Chat organization updated.")
        save.bind(on_release=_save)
        field.ti.bind(on_text_validate=_save)
        row.add_widget(cancel); row.add_widget(save); c.add_widget(row)
        m.add_widget(c); m.open()

    @staticmethod
    def _chat_markdown(session: dict) -> str:
        title = session.get("title", "Chat")
        parts = [f"# {title}"]
        for item in session.get("items", []):
            role = item.get("role", "message")
            if role == "user":
                label = "You"
            elif role in ("ai_text", "ai_image"):
                label = "Blackout AI"
            else:
                label = role.title()
            content = item.get("content", "")
            parts.append(f"**{label}**\n\n{content}")
        return "\n\n---\n\n".join(parts).rstrip() + "\n"

    def _share_chat(self, idx: int):
        if not self.sessions or idx < 0 or idx >= len(self.sessions):
            self._set_footer("[SHARE] No chat is selected.")
            return
        s = self.sessions[idx]
        if not s.get("items"):
            self._set_footer("[SHARE] This chat is empty.")
            return
        os.makedirs(EXPORTS_DIR, exist_ok=True)
        safe_title = re.sub(r"[^a-zA-Z0-9_-]+", "_", s.get("title", "Chat"))[:32] or "Chat"
        file_path = os.path.join(EXPORTS_DIR, f"shared_{safe_title}_{int(time.time())}.md")
        markdown = self._chat_markdown(s)
        try:
            with open(file_path, "w", encoding="utf-8") as out:
                out.write(markdown)
        except OSError as exc:
            self._set_footer(f"[SHARE ERROR] Could not export: {exc}")
            return
        copied = False
        try:
            pyperclip.copy(markdown)
            copied = True
        except Exception:
            # Tk clipboard is a fallback when pyperclip has no Windows clipboard backend.
            try:
                import tkinter as tk
                root = tk.Tk(); root.withdraw()
                root.clipboard_clear(); root.clipboard_append(markdown); root.update()
                root.destroy(); copied = True
            except Exception:
                pass
        message = "Copied and exported" if copied else "Exported (clipboard unavailable)"
        self._set_footer(f"[SHARE] {message}: {file_path}")

    def summarize_chat(self):
        if not self.sessions or self.active_idx < 0 or self.active_idx >= len(self.sessions):
            self._set_footer("[SUMMARY] No chat is selected.")
            return
        sess = self.sessions[self.active_idx]
        if not sess.get("items"):
            self._set_footer("[SUMMARY] This chat is empty.")
            return
        if sess.get("locked"):
            self._set_footer("[LOCKED] Unlock this chat before adding a summary.")
            return
        if not self.base_url:
            self._set_footer("[SUMMARY] GPU server is offline. Start Colab, run the notebook, then retry.")
            return
        if not self._has_server_token():
            self._set_footer("[SUMMARY] Add the same server token in GPU Settings and Colab Secrets.")
            self.open_colab_settings()
            return
        live = self._add_text("Summarizing this conversation…", pulse=True)
        threading.Thread(target=self._summary_worker, args=(sess, live), daemon=True).start()

    def _summary_worker(self, sess: dict, live):
        try:
            transcript = []
            for item in sess.get("items", []):
                role = item.get("role", "message")
                content = item.get("content", "")
                if role == "user": transcript.append(f"User: {content}")
                elif role == "ai_text": transcript.append(f"Assistant: {content}")
                elif role == "ai_image": transcript.append(f"Assistant generated an image: {content}")
            context = "\n\n".join(transcript)[-24000:]
            prompt = (
                "Summarize this conversation like a clear ChatGPT conversation recap. "
                "Use headings for Overview, Key points, Decisions, Open questions, and Next steps "
                "when those sections are supported. Do not invent anything. Preserve names, "
                "numbers, constraints, and the user's intent.\n\n" + context
            )
            response = requests.post(
                f"{self.base_url}/chat",
                headers=self._server_headers(),
                json={"prompt": prompt, "history": [], "memories": [], "files": [],
                      "resolution": int(self.sel_res), "thinking_level": self.think_lvl,
                      "force_image": False},
                stream=True, timeout=300,
            )
            if response.status_code != 200:
                raise RuntimeError(f"Server returned HTTP {response.status_code}: {response.text[:200]}")
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            chunks = []
            for chunk in response.iter_content(chunk_size=256):
                if chunk:
                    chunks.append(decoder.decode(chunk, final=False))
            chunks.append(decoder.decode(b"", final=True))
            summary = "".join(chunks).strip()
            summary = re.sub(r"<SAVE_MEMORY>[\s\S]*?</SAVE_MEMORY>", "", summary, flags=re.I).strip()
            if not summary:
                raise RuntimeError("The model returned an empty summary.")
            # Only save when the selected conversation is still the same session object.
            summary_item = {"role": "ai_text", "content": "## Conversation summary\n\n" + summary,
                            "time": time.strftime("%H:%M:%S")}
            sess.setdefault("items", []).append(summary_item)
            sess["updated_at"] = time.time()
            self._save_sessions()
            def _finish(_dt):
                Animation.cancel_all(live)
                if self.active_idx < len(self.sessions) and self.sessions[self.active_idx] is sess:
                    if live.parent: live.parent.parent.remove_widget(live.parent)
                    self._add_ai(summary_item["content"])
                    self.chat_scroll.scroll_y = 0
                else:
                    live.text = "Summary saved to the conversation."
                    live.opacity = 1
                self._set_footer("[SUMMARY] Conversation summary added.")
            Clock.schedule_once(_finish, 0)
        except Exception as exc:
            def _error(_dt, message=str(exc)):
                Animation.cancel_all(live)
                live.opacity = 1
                live.text = f"[SUMMARY ERROR] {message[:220]}"
                self._set_footer("[SUMMARY] Could not complete the summary. Check the GPU connection and token.")
            Clock.schedule_once(_error, 0)

    def _rename_chat(self, idx: int):
        s = self.sessions[idx]
        if s.get("locked"):
            self._set_footer("[LOCKED] Unlock this chat before renaming it.")
            return
        m = ModalView(size_hint=(None, None), size=(dp(400), dp(185)), background="", background_color=(0, 0, 0, 0.6), auto_dismiss=True)
        c = CurvedBox(orientation="vertical", bg_color=C_SIDEBAR, border_color=C_BORDER, radius=18, padding=dp(20), spacing=dp(12))
        c.add_widget(Label(text="RENAME CHAT", color=C_WHITE, font_size=sp(14), bold=True, size_hint_y=None, height=dp(24)))
        ti = self._inp("New title..."); ti.ti.text = s.get("title", ""); c.add_widget(ti)
        br = BoxLayout(orientation="horizontal", spacing=dp(10), size_hint_y=None, height=dp(38))
        def _ok(*a):
            if ti.ti.text.strip():
                s["title"] = ti.ti.text.strip()
                if self.current_user: LocalChatStore.save(self.current_user["email"], self.sessions)
                self._refresh_sb()
            m.dismiss()
        b1 = CurvedButton(text="Cancel", bg_color=C_PILL, hover_color=C_HOVER); b1.bind(on_release=lambda *a: m.dismiss())
        b2 = CurvedButton(text="Save", bg_color=C_ACCENT, hover_color=C_SILVER, text_color=C_ACCENT_TXT, border_color=None); b2.bind(on_release=_ok)
        ti.ti.bind(on_text_validate=_ok); br.add_widget(b1); br.add_widget(b2); c.add_widget(br); m.add_widget(c); m.open()

    def _del_chat(self, idx: int):
        if idx < 0 or idx >= len(self.sessions):
            return
        if self.sessions[idx].get("locked"):
            self._set_footer("[LOCKED] Unlock this chat before deleting it.")
            return
        self.sessions.pop(idx)
        if not self.sessions: self.sessions, self.active_idx = [{"id": int(time.time() * 1000), "title": "New chat", "items": []}], 0
        else: self.active_idx = min(self.active_idx, len(self.sessions) - 1)
        if self.current_user: LocalChatStore.save(self.current_user["email"], self.sessions)
        self.show_archived = False
        self._refresh_sb(); self._render_sess()

    def _show_mems(self):
        mems = UserMemoryStore.load(self.current_user["email"] if self.current_user else "default")
        self._add_text("Personal Intelligence (Encrypted on device):\n" + ("\n".join(f"• {x}" for x in mems) or "• None yet."))

    def show_lib(self):
        self.chat_stream.clear_widgets(); n = 0
        for s in self.sessions:
            for it in s.get("items", []):
                if it.get("role") == "ai_text":
                    for m in re.finditer(r"```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```", it.get("content", "")):
                        self.chat_stream.add_widget(CodeBlockCard(m.group(1) or "Code", m.group(2), self._set_footer)); n += 1
        if not n: self._add_text("No code snippets in your Library yet.")

    def show_gal(self):
        self.chat_stream.clear_widgets(); n = 0
        for s in self.sessions:
            for it in s.get("items", []):
                if it.get("role") == "ai_image" and os.path.exists(it.get("image_path", "")):
                    self.chat_stream.add_widget(InlineImageCard(it["image_path"], it.get("content", ""), self._set_footer, lambda p, t: self.open_viewer(p, t, True))); n += 1
        if not n: self._add_text("No generated images yet.")

    def _render_sess(self):
        self.chat_stream.clear_widgets()
        visible = self._visible_chat_indices()
        if self.show_archived and not visible:
            self._add_text("No archived chats yet. Archive a conversation from the three-dot menu to find it here.")
            return
        if self.active_idx not in visible and visible:
            self.active_idx = visible[0]
        if not self.sessions:
            self._add_text("Start a new chat to begin.")
            return
        sess = self.sessions[self.active_idx]
        if not sess["items"]:
            welcome = AnchorLayout(anchor_x="center", size_hint_y=None, height=dp(190))
            w = BoxLayout(orientation="vertical", spacing=dp(10), size_hint=(None, None),
                          width=min(dp(760), max(dp(280), Window.width - dp(380))), height=dp(128))
            title = Label(text="What can I help you with?", color=C_WHITE, font_size=sp(25),
                          bold=True, halign="center", valign="middle", size_hint_y=None, height=dp(48))
            title.bind(size=lambda i, v: setattr(i, "text_size", v))
            sub = Label(text="Ask a question, explore an idea, or create something new.",
                        color=C_MUTED, font_size=sp(13), halign="center", valign="middle")
            sub.bind(size=lambda i, v: setattr(i, "text_size", v))
            w.add_widget(title); w.add_widget(sub); welcome.add_widget(w)
            self.chat_stream.add_widget(welcome)
            return
        for it in sess["items"]:
            if it["role"] == "user": self._add_user(it["content"])
            elif it["role"] == "ai_text": self._add_ai(it["content"])
            elif it["role"] == "ai_image" and os.path.exists(it.get("image_path", "")):
                self.chat_stream.add_widget(InlineImageCard(it["image_path"], it.get("content", ""), self._set_footer, lambda p, t: self.open_viewer(p, t, True)))
        Clock.schedule_once(lambda dt: setattr(self.chat_scroll, "scroll_y", 0), 0.08)

    def _add_user(self, txt: str):
        row = AnchorLayout(anchor_x="right", size_hint_y=None)
        bubble_width = min(dp(680), max(dp(250), self.chat_stream.width * 0.72))
        b = CurvedBox(
            orientation="vertical", bg_color=C_PILL, border_color=None,
            radius=[dp(20), dp(20), dp(6), dp(20)], padding=[dp(16), dp(12)],
            size_hint=(None, None), width=bubble_width,
        )
        content = BoxLayout(orientation="vertical", size_hint=(1, None), spacing=dp(4))
        wrapped_lines = []
        for paragraph in txt.splitlines() or [txt]:
            wrapped_lines.extend(textwrap.wrap(paragraph, width=72, break_long_words=True,
                                               break_on_hyphens=False) or [""])
        long_prompt = len(wrapped_lines) > 3
        preview = "\n".join(wrapped_lines[:3]).rstrip() + (" …" if long_prompt else "")
        expanded = {"value": False}
        label = Label(text=preview, color=C_WHITE, font_size=sp(13.5), bold=False,
                      halign="left", valign="top", size_hint=(1, None))
        label.bind(width=lambda inst, width: setattr(inst, "text_size", (width, None)))
        content.add_widget(label)
        more_btn = None
        if long_prompt:
            more_btn = CurvedButton(text="Show more  ▾", bg_color=(0, 0, 0, 0),
                                    hover_color=C_HOVER, text_color=C_MUTED, border_color=None,
                                    radius=8, font_size=sp(11), bold=False,
                                    size_hint=(None, None), size=(dp(112), dp(24)))
            content.add_widget(more_btn)

        def _fit(*_):
            label.height = max(dp(22), label.texture_size[1])
            extras = dp(4) + more_btn.height if more_btn is not None else 0
            content.height = label.height + extras
            b.height = content.height + dp(24)
            row.height = b.height + dp(6)

        def _toggle(*_):
            expanded["value"] = not expanded["value"]
            label.text = txt if expanded["value"] else preview
            if more_btn:
                more_btn.set_text("Show less  ▴" if expanded["value"] else "Show more  ▾")
            Clock.schedule_once(_fit, 0)

        if more_btn:
            more_btn.bind(on_release=_toggle)
        label.bind(texture_size=lambda *_: Clock.schedule_once(_fit, 0))
        content.bind(width=lambda *_: Clock.schedule_once(_fit, 0))
        b.add_widget(content)
        row.add_widget(b)
        self.chat_stream.add_widget(row)
        Clock.schedule_once(_fit, 0)

    def _add_text(self, txt: str, pulse=False):
        content = txt.strip()
        if not content:
            return None
        row = AnchorLayout(anchor_x="center", size_hint_y=None)
        label = Label(text=content, color=C_SILVER, font_size=sp(14), halign="left",
                      valign="top", size_hint=(None, None))

        def _layout(*_):
            available = max(dp(250), row.width - dp(44))
            label.width = min(dp(820), available)
            label.text_size = (label.width, None)

        def _height(*_):
            label.height = max(dp(24), label.texture_size[1] + dp(8))
            row.height = label.height + dp(4)

        row.bind(width=lambda *_: _layout())
        label.bind(texture_size=lambda *_: _height())
        row.add_widget(label)
        self.chat_stream.add_widget(row)
        Clock.schedule_once(lambda _dt: (_layout(), _height()), 0)
        if pulse:
            anim = Animation(opacity=0.35, d=0.55) + Animation(opacity=1.0, d=0.55)
            anim.repeat = True
            anim.start(label)
        return label

    def _add_ai(self, md: str):
        pos = 0
        for m in re.finditer(r"```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```", md):
            if md[pos:m.start()].strip():
                self._add_text(md[pos:m.start()])
            code_row = AnchorLayout(anchor_x="center", size_hint_y=None)
            code_card = CodeBlockCard(m.group(1) or "Code", m.group(2), self._set_footer,
                                      size_hint=(None, None), width=min(dp(820), max(dp(250), self.chat_stream.width - dp(44))))
            code_card.bind(height=lambda _i, h, r=code_row: setattr(r, "height", h))
            code_row.bind(width=lambda r, _w, card=code_card: setattr(card, "width", min(dp(820), max(dp(250), r.width - dp(44)))))
            code_row.add_widget(code_card)
            self.chat_stream.add_widget(code_row)
            Clock.schedule_once(lambda _dt, c=code_card, r=code_row: setattr(r, "height", c.height), 0)
            pos = m.end()
        if md[pos:].strip():
            self._add_text(md[pos:])

    def send_msg(self, force_image=False):
        raw = self.prompt_ti.text.strip()
        if not raw and not self.attached_files: return
        sess = self.sessions[self.active_idx]
        if sess.get("locked"):
            self._set_footer("[LOCKED] Unlock this chat before sending another message.")
            return
        if not self._has_server_token():
            self._set_footer("[GPU] Add the same server token in GPU Settings and Colab Secrets.")
            self.open_colab_settings()
            return
        em = self.current_user["email"] if self.current_user else "default"
        if raw: UserMemoryStore.extract(em, raw)
        if self.url_in.ti.text.strip().startswith("http"): self._set_url(self.url_in.ti.text)
        if not self.base_url: self._set_footer("[OPENING CHROME] Launching Colab..."); self.launch_colab(); return

        files = list(self.attached_files); self.attached_files.clear(); self.prompt_ti.text = ""; self._refresh_att(); self.auth.touch()
        disp = (raw or "Analyze attached file(s)") + (f"\n[Attached: {', '.join(f['name'] for f in files)}]" if files else "")
        if sess["title"] == "New chat": sess["title"] = disp[:30]
        sess["updated_at"] = time.time()
        sess["items"].append({"role": "user", "content": disp, "time": time.strftime("%H:%M:%S")})
        self._refresh_sb()
        if self.current_user: LocalChatStore.save(self.current_user["email"], self.sessions)
        self._add_user(disp); live = self._add_text("Thinking...", pulse=True)
        Clock.schedule_once(lambda dt: setattr(self.chat_scroll, "scroll_y", 0), 0.05)
        threading.Thread(target=self._stream_worker, args=(raw or "Analyze attached files.", sess, force_image, live, files), daemon=True).start()

    def _stream_worker(self, prompt, sess, force_img, live, files):
        try:
            em = self.current_user["email"] if self.current_user else "default"
            hist, lu = [], None
            for it in sess["items"][-9:-1]:
                if it["role"] == "user": lu = it["content"]
                elif it["role"] == "ai_text" and lu: hist.append({"user": lu, "ai": it["content"][:800]}); lu = None
            res = requests.post(f"{self.base_url}/chat", headers=self._server_headers(), json={"prompt": prompt, "history": hist, "memories": UserMemoryStore.load(em), "files": files, "resolution": int(self.sel_res), "negative_prompt": self.neg_prompt, "force_image": force_img, "dev_mode": bool(self.current_user and self.current_user.get("dev_mode")), "thinking_level": self.think_lvl, "user_name": (self.current_user or {}).get("name", "User")}, stream=True, timeout=300)
            if res.status_code != 200:
                detail = "Server token mismatch. Match GPU Settings with the Colab Secret." if res.status_code == 401 else res.text[:180]
                Clock.schedule_once(lambda dt, code=res.status_code, msg=detail: (Animation.cancel_all(live), setattr(live, "opacity", 1), setattr(live, "text", f"[HTTP {code}] {msg}")), 0); return
            dec, full, mk, hit = codecs.getincrementaldecoder("utf-8")(errors="replace"), "", "__IMAGE_JSON__:", False
            for ch in res.iter_content(chunk_size=32):
                if ch:
                    p = dec.decode(ch, False)
                    if p:
                        full += p
                        if not hit:
                            if mk in full: hit = True
                            else: Clock.schedule_once(lambda dt, t=re.sub(r"<SAVE_MEMORY>[\s\S]*?</SAVE_MEMORY>", "", full): setattr(live, "text", t), 0)
            full += dec.decode(b"", True)
            for mm in re.finditer(r"<SAVE_MEMORY>([\s\S]*?)</SAVE_MEMORY>", full, re.I): UserMemoryStore.add(em, mm.group(1))
            clean = re.sub(r"<SAVE_MEMORY>[\s\S]*?</SAVE_MEMORY>", "", full, flags=re.I)

            if mk in clean:
                jd = json.loads(clean.split(mk, 1)[1].strip().splitlines()[0])
                ip = os.path.join(CHAT_IMAGES_DIR, f"img_{int(time.time() * 1000)}.bimg")
                AppVault.write_bytes(ip, base64.b64decode(jd["data"].split(",")[1]))
                pt = jd.get("prompt", prompt)
                sess["items"].append({"role": "ai_image", "content": pt, "image_path": ip, "time": time.strftime("%H:%M:%S")})
                if self.current_user: LocalChatStore.save(self.current_user["email"], self.sessions)
                def _im(dt):
                    Animation.cancel_all(live)
                    if live in self.chat_stream.children: self.chat_stream.remove_widget(live)
                    self.chat_stream.add_widget(InlineImageCard(ip, pt, self._set_footer, lambda p, t: self.open_viewer(p, t, True)))
                    self.chat_scroll.scroll_y = 0
                Clock.schedule_once(_im, 0); return

            final = clean.strip()
            sess["items"].append({"role": "ai_text", "content": final, "time": time.strftime("%H:%M:%S")})
            sess["updated_at"] = time.time()
            if self.current_user: LocalChatStore.save(self.current_user["email"], self.sessions)
            def _fin(dt):
                Animation.cancel_all(live)
                if live in self.chat_stream.children: self.chat_stream.remove_widget(live)
                self._add_ai(final); Clock.schedule_once(lambda d: setattr(self.chat_scroll, "scroll_y", 0), 0.05)
            Clock.schedule_once(_fin, 0)
        except Exception as e:
            Clock.schedule_once(lambda dt, err=e: (Animation.cancel_all(live), setattr(live, "opacity", 1), setattr(live, "text", f"[Connection Error: {err}]")), 0)

    def logout(self):
        self.colab.stop()
        if self.current_user:
            LocalChatStore.save(self.current_user["email"], self.sessions)
            if self.current_user.get("dev_mode") and self.current_user.get("redeemed_token"):
                self.auth.finalize_token_used(self.current_user["redeemed_token"], self.current_user)
        self.auth.data["last_logged_in"], self.auth.data["last_active_ts"] = "", 0
        self.auth.save(); self.current_user = None
        self._show_auth("Signed out. Vault remains encrypted.")


if __name__ == "__main__":
    BlackoutKivyApp().run()
