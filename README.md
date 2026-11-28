# Echo

the owner's digital self, made for the loved one. Everything runs on this Mac; nothing is sent to the internet.

## Everyday use (for the loved one)
- **Echo starts by himself** when the Mac is turned on and you log in. His window opens on the left half of the screen.
- **To open him again:** click **Echo** in the Dock or in the Applications folder (your face icon).
- **To talk:** say **"Hey Echo"**, then talk normally. Say **"that's all"** when you're done, or just stop talking.
  You can also hold the **Space bar** while you talk, or type.
- His window opens on the **left half of the screen**. (Please keep it windowed: full screen interferes with his face.)
- The first time, Chrome asks to use the microphone: click **Allow**.
- The red **MIC ON** at the top left means he can hear you.

## If something isn't working
1. Close Echo's window and click the Echo icon again (he waits until he's ready).
2. Restart the Mac. Everything starts by itself.
3. His recordings, photos and voice live on the **Samsung SSD ("External storage")**. Keep it plugged in;
   without it he uses a stand-in voice and a simple face.

## For whoever looks after Echo
Echo runs entirely on this Mac. Everything you need is in `~/Echo/docs/`:

| Guide | When you need it |
|---|---|
| TROUBLESHOOTING.md | something isn't working |
| BACKUP_AND_RECOVERY.md | after recording sessions, or if a drive fails |
| PC_SETUP.md | rebuilding on a new Mac, start/stop commands |
| SECURITY.md | what data exists, where, and who can reach it |
| ANDROID_SETUP.md | the phone app and copying recordings |
| MODEL_SETUP.md | the AI models and how the owner's voice, face and personality are made |
| ARCHITECTURE.md, DATASET_FORMAT.md | how it all fits together |
| THIRD_PARTY_LICENSES.md, BENCHMARKS.md | licences and measured performance |

Progress, known issues and the next steps are in `STATUS.md`.

**Daydream (the owner's development Mac only):** say or type "daydream" and a hard task; Echo thinks it through with the
tower's model and Claude, says when he goes in and comes out, and "wake up" stops it. "daydream report" gives the
scores. Test set: `.venv/bin/python scripts/daydream_set.py`. Settings: `config/echo.yaml` (example:
`config/echo.example.yaml`) and the "daydream" job in `config/claude.json`. It is off and hidden on any other
machine.

Everyday care: keep the Samsung SSD ("External storage") plugged in, and after new recordings run
`~/Echo/scripts/backup_dataset.sh`.

- **the loved one's documents / Google Drive:** `docs/GOOGLE_SETUP.md` (one-time setup), page "the loved one’s documents" in Echo's window.
- **the loved one's phone app (Echo Classroom):** `docs/CLASSROOM_APP.md`; build: `cd classroom-android && JAVA_HOME=/opt/homebrew/opt/openjdk@17 ./gradlew assembleRelease`, then `uv run python -m teacher.upload_apk`.

## System requirements

**Supported today: macOS on Apple Silicon only.** Every model runs on the Mac's built-in GPU (Metal, through MLX,
Ollama and PyTorch MPS). Measured on the Mac mini M4 with 16 GB that Echo was built on:

| Part | Model | GPU / unified memory while running |
|---|---|---|
| Thinking (LLM) | llama3.1:8b (Ollama, 4-bit) | ≈ 4.9 GB, ≈ 19 tokens/s |
| the owner's voice | Qwen3-TTS 0.6B (MLX) | ≈ 2.6 GB, ≈ 1.3× faster than real time on its own |
| Listening | Parakeet TDT 0.6B v2 (MLX) | ≈ 2.6 GB, ≈ 0.13 s per question |
| Face pictures (offline builds only) | LivePortrait (PyTorch MPS) | peak ≈ 5 GB, ≈ 1.3 s per frame |

- **Minimum:** Apple M1 or newer, 16 GB unified memory, macOS 14+, ~25 GB free disk for models + an external SSD for recordings.
- **Recommended:** M4 or newer (or M-Pro/Max) with 24 GB+. With 16 GB, the voice slows down while the LLM is still writing
  (see `scripts/bench_voice_gaps.py`); more memory and GPU cores leave headroom.
- Phone apps: Android 10+ (front camera and microphone).

**Windows (planned, not yet supported).** A future version may run on Windows 10/11 with an NVIDIA GPU (CUDA 12):
the LLM through Ollama, and the voice, listening and face models through their PyTorch/CUDA versions instead of MLX.
Expected GPU needs: **minimum NVIDIA RTX with 8 GB VRAM** (e.g. RTX 3060 8 GB / 4060) plus 16 GB system RAM;
**recommended 12–16 GB VRAM** (e.g. RTX 3060 12 GB, 4070, 4080) so the LLM, voice and listening models stay loaded
together. AMD and Intel GPUs are not planned. These are estimates from the Mac measurements and have not been tested.

## Versions
What changed in each version is in `CHANGELOG.md`.
