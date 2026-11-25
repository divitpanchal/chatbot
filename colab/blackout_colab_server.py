import os, sys, gc, glob, site, ctypes, html, json, time, base64, subprocess, urllib.request, importlib.util, re, threading, hmac
from io import BytesIO

GITHUB_REPO = os.getenv("BLACKOUT_GITHUB_REPO", "divitpanchal/chatbot").strip()
GITHUB_PAT = os.getenv("GITHUB_PAT", "").strip()  # Colab Secret only; never commit a real token.
SERVER_TOKEN = os.getenv("BLACKOUT_SERVER_TOKEN", "").strip()
if len(SERVER_TOKEN) < 24:
    raise RuntimeError("Set BLACKOUT_SERVER_TOKEN in Colab Secrets (at least 24 characters) and use the same value in Blackout AI GPU Settings.")

subprocess.run(["pkill", "-f", "cloudflared"], check=False)
if os.path.exists("cf.log"): os.remove("cf.log")

def run_live(cmd, desc, custom_env=None):
    print(f"\n[SETUP] {desc}", flush=True)
    env = custom_env or os.environ.copy(); env["PYTHONUNBUFFERED"] = "1"
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, env=env)
    for line in iter(p.stdout.readline, ""): sys.stdout.write(line); sys.stdout.flush()
    p.stdout.close(); return p.wait()

if any(importlib.util.find_spec(p) is None for p in ["fastapi", "uvicorn", "diffusers", "accelerate", "huggingface_hub", "requests", "transformers"]):
    run_live([sys.executable, "-m", "pip", "install", "-q", "fastapi", "uvicorn", "huggingface_hub", "pydantic", "requests", "diffusers", "transformers", "accelerate", "torch", "pillow", "nvidia-cuda-runtime-cu12", "nvidia-cublas-cu12"], "Installing Core Packages")

if importlib.util.find_spec("llama_cpp") is None:
    r = run_live([sys.executable, "-m", "pip", "install", "-q", "llama-cpp-python", "--extra-index-url", "https://abetlen.github.io/llama-cpp-python/whl/cu121"], "Installing llama-cpp-python CUDA")
    if r != 0 or importlib.util.find_spec("llama_cpp") is None:
        ec = os.environ.copy(); ec["CMAKE_ARGS"] = "-DGGML_CUDA=on"
        run_live([sys.executable, "-m", "pip", "install", "--no-cache-dir", "llama-cpp-python"], "Compiling llama-cpp-python", ec)

for root in site.getsitepackages() + ["/usr/local/cuda/lib64", "/usr/local/cuda-12/lib64"]:
    for d in glob.glob(os.path.join(root, "nvidia", "*", "lib")):
        for lib in ["libcudart.so.12", "libcublasLt.so.12", "libcublas.so.12"]:
            so = os.path.join(d, lib)
            if os.path.exists(so):
                try: ctypes.CDLL(so, mode=ctypes.RTLD_GLOBAL)
                except Exception: pass

import requests as http_requests, torch, uvicorn
from PIL import Image as PILImage
from huggingface_hub import hf_hub_download
from llama_cpp import Llama
from diffusers import AutoPipelineForText2Image, EulerAncestralDiscreteScheduler
from transformers import BlipProcessor, BlipForConditionalGeneration
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse, JSONResponse
from pydantic import BaseModel

GPU_NAME = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU ONLY"
print(f"Active Compute Device: {GPU_NAME}", flush=True)

CODING_MODELS = {
    "qwen-7b": {"name": "Qwen 2.5 7B", "repo": "bartowski/Qwen2.5-Coder-7B-Instruct-GGUF", "file": "Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf"},
    "deepseek-7b": {"name": "DeepSeek-R1 7B", "repo": "bartowski/DeepSeek-R1-Distill-Qwen-7B-GGUF", "file": "DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf"},
    "qwen-14b": {"name": "Qwen 2.5 14B", "repo": "Qwen/Qwen2.5-Coder-14B-Instruct-GGUF", "file": "qwen2.5-coder-14b-instruct-q4_k_m.gguf"},
    "qwen-3b": {"name": "Qwen 2.5 3B", "repo": "bartowski/Qwen2.5-Coder-3B-Instruct-GGUF", "file": "Qwen2.5-Coder-3B-Instruct-Q4_K_M.gguf"},
}
IMG_RE = re.compile(r"^(?:/img\s+|/image\s+|(?:please\s+|can you\s+)?(?:create|generate|draw|make|render|paint|design)\s+(?:me\s+)?(?:an?\s+)?(?:hd\s+|realistic\s+)?(?:image|picture|photo|art|illustration|logo|wallpaper|poster|portrait)\b(?:\s*(?:of|for|showing))?\s*)", re.I)
WEB_RE = re.compile(r"(?:^/s\s+|\b(?:latest|current|today|yesterday|news|weather|price|stock|score|who is|what is|when did|update|release|2025|2026|right now)\b)", re.I)

llm, img_pipe, blip_proc, blip_mod, cur_key, status_msg = None, None, None, None, "qwen-7b", "Ready"
model_lock = threading.Lock()

def unload_all():
    global llm, img_pipe
    llm = img_pipe = None; gc.collect()
    if torch.cuda.is_available(): torch.cuda.empty_cache()

def load_llm(k):
    global llm, cur_key, status_msg
    info = CODING_MODELS[k]; status_msg = f"Loading {info['name']}..."; unload_all()
    p = hf_hub_download(repo_id=info["repo"], filename=info["file"])
    llm = Llama(model_path=p, n_gpu_layers=-1 if torch.cuda.is_available() else 0, n_ctx=8192, n_batch=512, verbose=False)
    cur_key, status_msg = k, "Ready"

def describe_attached_image(b64_str: str) -> str:
    global blip_proc, blip_mod
    try:
        im = PILImage.open(BytesIO(base64.b64decode(b64_str))).convert("RGB")
        if blip_proc is None:
            blip_proc = BlipProcessor.from_pretrained("Salesforce/blip-image-captioning-base")
            blip_mod = BlipForConditionalGeneration.from_pretrained("Salesforce/blip-image-captioning-base")
        inp = blip_proc(im, return_tensors="pt")
        out = blip_mod.generate(**inp, max_new_tokens=60)
        cap = blip_proc.decode(out[0], skip_special_tokens=True)
        return f"Image ({im.width}x{im.height}px) visual description: {cap}"
    except Exception as e:
        return f"Attached image (vision fallback: {e})"

def render_img(prompt, neg, res):
    global img_pipe, status_msg
    if img_pipe is None:
        status_msg = "Loading SDXL..."; unload_all()
        img_pipe = AutoPipelineForText2Image.from_pretrained("Lykon/dreamshaper-xl-v2-turbo", dtype=torch.float16 if torch.cuda.is_available() else torch.float32, variant="fp16", use_safetensors=True)
        img_pipe.scheduler = EulerAncestralDiscreteScheduler.from_config(img_pipe.scheduler.config, timestep_spacing="trailing")
        if torch.cuda.is_available(): img_pipe.to("cuda")
    dim = res if res in [512, 768, 1024, 1040] else 1040
    status_msg = f"Rendering {dim}p HD..."
    with torch.inference_mode():
        im = img_pipe(prompt=prompt, negative_prompt=neg, num_inference_steps=6, guidance_scale=2.0, width=dim, height=dim).images[0]
    buf = BytesIO(); im.save(buf, format="PNG"); status_msg = "Ready"
    return {"prompt": prompt, "data": f"data:image/png;base64,{base64.b64encode(buf.getvalue()).decode()}"}

def web_search(q):
    try:
        r = http_requests.post("https://html.duckduckgo.com/html/", data={"q": q}, headers={"User-Agent": "Mozilla/5.0"}, timeout=7)
        snips = [html.unescape(re.sub(r"<[^>]+>", "", s)).strip() for s in re.findall(r'<a class="result__snippet[^>]*>(.*?)</a>', r.text, re.S)[:5]]
        return "\n".join(f"- {s}" for s in snips if s)
    except Exception: return ""

def _keepalive():
    while True:
        time.sleep(180)
        try:
            if torch.cuda.is_available(): _t = torch.zeros(1, device="cuda"); del _t
            print(f"[KEEP-ALIVE] {time.strftime('%H:%M:%S')} | {GPU_NAME}", flush=True)
        except Exception: pass

with model_lock: load_llm("qwen-7b")
threading.Thread(target=_keepalive, daemon=True).start()
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

@app.middleware("http")
async def require_app_token(request: Request, call_next):
    supplied = request.headers.get("X-Blackout-Token", "")
    if not hmac.compare_digest(supplied, SERVER_TOKEN):
        return JSONResponse(status_code=401, content={"detail": "Unauthorized Blackout client"})
    return await call_next(request)

class ChatReq(BaseModel):
    prompt: str; history: list = []; memories: list = []; files: list = []; web_context: str = ""
    user_name: str = "User"; resolution: int = 1040; negative_prompt: str = "blurry, low quality, watermark"
    force_image: bool = False; dev_mode: bool = False; thinking_level: str = "Medium"

class SwitchReq(BaseModel):
    model_key: str

@app.get("/keepalive")
def ka(): return {"alive": True, "gpu": torch.cuda.is_available(), "gpu_name": GPU_NAME}

@app.get("/state")
def st():
    v = {"used": 0.0, "total": 15.0}
    if torch.cuda.is_available():
        fb, tb = torch.cuda.mem_get_info()
        v = {"used": round((tb - fb) / 1024**3, 1), "total": round(tb / 1024**3, 1)}
    return {"current_model": cur_key, "status": status_msg, "vram": v, "gpu_name": GPU_NAME}

@app.post("/switch-model")
def sw(req: SwitchReq):
    if req.model_key in CODING_MODELS:
        def _run():
            with model_lock: load_llm(req.model_key)
        threading.Thread(target=_run, daemon=True).start()
    return {"status": "switching"}

@app.post("/chat")
def chat(req: ChatReq):
    def gen():
        global status_msg
        msg = req.prompt.strip(); m_img = IMG_RE.match(msg)
        with model_lock:
            if req.force_image or m_img:
                subj = (msg[m_img.end():].strip() if m_img else msg) or msg
                yield f"Rendering {req.resolution}p HD Image: `{subj}`...\n"
                yield f"\n__IMAGE_JSON__:{json.dumps(render_img(subj, req.negative_prompt, req.resolution))}\n"; return

            wctx = req.web_context.strip()
            if not wctx and WEB_RE.search(msg):
                wctx = web_search(msg[3:].strip() if msg.lower().startswith("/s ") else msg)

            file_blocks = []
            for f in req.files or []:
                nm = f.get("name", "file")
                if f.get("is_image") and f.get("b64"):
                    desc = describe_attached_image(f["b64"])
                    file_blocks.append(f"--- Attached Image: {nm} ---\n{desc}")
                else:
                    body = (f.get("content") or "").strip()[:14000]
                    if body: file_blocks.append(f"--- Attached File: {nm} ---\n{body}")

            if llm is None: load_llm(cur_key)
            status_msg = f"Thinking ({cur_key})..."
            mems = "\n".join(f"- {m}" for m in req.memories) or "None"
            sys_p = (
                f"You are Blackout AI assisting {req.user_name}. Depth: {req.thinking_level}.\n"
                f"Remembered User Facts:\n{mems}\n"
                f"Rules:\n"
                f"- Always use Attached Files and Live Web Search Results directly when provided.\n"
                f"- Remember personal user preferences by emitting <SAVE_MEMORY>fact</SAVE_MEMORY>.\n"
                f"- If asked to draw/generate a new image, output ONLY <GENERATE_IMAGE>prompt</GENERATE_IMAGE>."
            )
            msgs = [{"role": "system", "content": sys_p}]
            for t in req.history[-6:]:
                msgs.append({"role": "user", "content": t["user"]})
                msgs.append({"role": "assistant", "content": t["ai"]})

            parts = []
            if file_blocks: parts.append("ATTACHED FILES (READ CAREFULLY AND ANSWER ACCORDING TO THESE):\n" + "\n\n".join(file_blocks))
            if wctx: parts.append("LIVE WEB SEARCH RESULTS (USE FOR CURRENT FACTS):\n" + wctx)
            parts.append("USER PROMPT:\n" + msg)
            msgs.append({"role": "user", "content": "\n\n".join(parts)})

            full = ""
            for ch in llm.create_chat_completion(messages=msgs, stream=True):
                tok = ch["choices"][0].get("delta", {}).get("content", "")
                if tok: full += tok; yield tok
            im_tag = re.search(r"<GENERATE_IMAGE>([\s\S]*?)</GENERATE_IMAGE>", full, re.I)
            if im_tag:
                ip = im_tag.group(1).strip() or msg
                yield f"\n\nRendering {req.resolution}p HD Image: `{ip}`...\n"
                yield f"\n__IMAGE_JSON__:{json.dumps(render_img(ip, req.negative_prompt, req.resolution))}\n"
            status_msg = "Ready"
    return StreamingResponse(gen(), media_type="text/plain; charset=utf-8")

if not os.path.exists("./cloudflared"):
    urllib.request.urlretrieve("https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64", "./cloudflared")
    os.chmod("./cloudflared", 0o755)
with open("cf.log", "w") as lf: subprocess.Popen(["./cloudflared", "tunnel", "--url", "http://127.0.0.1:8000"], stdout=lf, stderr=lf)

public_url = None
for _ in range(30):
    time.sleep(1)
    if os.path.exists("cf.log"):
        m = re.search(r"https://[-a-z0-9]+\.trycloudflare\.com", open("cf.log").read())
        if m: public_url = m.group(0); break

print(f"\nBLACKOUT LIVE URL: {public_url}\n", flush=True)
if public_url and GITHUB_PAT:
    try:
        api = f"https://api.github.com/repos/{GITHUB_REPO}/contents/server_endpoint.json"
        h = {"Authorization": f"Bearer {GITHUB_PAT}", "Accept": "application/vnd.github+json"}
        rg = http_requests.get(api, headers=h, timeout=8)
        body = {"message": f"Auto-link {public_url}", "content": base64.b64encode(json.dumps({"url": public_url, "gpu": GPU_NAME, "updated_at": time.time()}).encode()).decode()}
        if rg.status_code == 200: body["sha"] = rg.json().get("sha")
        http_requests.put(api, headers=h, json=body, timeout=10)
    except Exception: pass

uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
