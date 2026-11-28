"""Configuration loading. Real configs live in config/*.yaml (gitignored)."""
from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent


class LLMConfig(BaseModel):
    backend: str = "ollama"  # "ollama" | "echo"
    host: str = "http://127.0.0.1:11434"
    model: str = "llama3.1:8b"
    temperature: float = Field(0.7, ge=0.0, le=2.0)
    timeout_s: float = 120.0
    keep_alive: str = "24h"  # keep the model in memory so a reply after a quiet spell isn't slow
    think: bool | None = None   # thinking models (qwen3.5): True/False; None = don't say (other models)
    options: dict[str, float | int] = Field(default_factory=dict)   # extra sampling settings: top_p, top_k, min_p, …
    think_model: str | None = None   # hard questions think on this model (core/llm.py think_s); None = the everyday model thinks
    code_model: str | None = None   # answers plain programming requests (core/codetask.py); None = the everyday model for everything


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"  # never bind publicly by default
    port: int = Field(8765, ge=1024, le=65535)


class VoiceConfig(BaseModel):
    stt_model: str = "mlx-community/whisper-large-v3-turbo"
    language: str | None = "en"
    tts_url: str = "http://127.0.0.1:8766"  # the fallback voice service (the owner's cloned Qwen3-TTS voice, tts/service.py); Vui (8768) speaks first, see core/server.py


class PersonaConfig(BaseModel):
    llm: LLMConfig = LLMConfig()
    voice: VoiceConfig = VoiceConfig()
    server: ServerConfig = ServerConfig()
    personality_file: str = "config/personality.yaml"
    log_dir: str = "logs"
    memory_db: str = "data/memory.sqlite"  # relative to project root unless absolute
    backup_dir: str = "data/backups"
    dataset_root: str = "/Volumes/External storage/EchoPersona-Data"  # Samsung 980 PRO
    personality_dir: str = "data/personality"   # draft + the owner-approved profile
    # who's talking (voice/speaker.py): voice profiles + model; threshold/margin from scripts/bench_speaker.py (2026-10-30)
    speakers_dir: str = "data/speakers"
    speaker_model: str = "models/speaker/wespeaker_en_voxceleb_resnet34.onnx"
    speaker_threshold: float = 0.72
    speaker_margin: float = 0.1
    # Echo asks the owner about his life (memory/curiosity.py): only to the owner's voice
    ask_enabled: bool = True
    ask_every_minutes: float = 30
    ask_min_turns: int = 4

    def resolve(self, p: str) -> Path:
        path = Path(p).expanduser()
        return path if path.is_absolute() else ROOT / path


def load_config(path: str | Path | None = None) -> PersonaConfig:
    path = Path(path) if path else ROOT / "config" / "echo.yaml"
    if not path.exists():
        return PersonaConfig()
    data = yaml.safe_load(path.read_text()) or {}
    # 11-17 review: these overrides used to be assigned AFTER validation, so a bad value was never checked. They go into the data first, then everything is validated together.
    if (m := os.environ.get("ECHO_LLM_MODEL")):   # benchmarks only: try another model without editing echo.yaml
        data.setdefault("llm", {})["model"] = m
    if (h := os.environ.get("ECHO_LLM_HOST")):    # benchmarks only (Phase 3): run the same suite against another computer's Ollama
        data.setdefault("llm", {})["host"] = h
    if (c := os.environ.get("ECHO_LLM_NUM_CTX")):   # benchmarks only: a remote Ollama may default to a 4,096 context and silently cut Echo's 6-7K prompt
        data.setdefault("llm", {}).setdefault("options", {})["num_ctx"] = int(c)
    if (t := os.environ.get("ECHO_LLM_THINK")):   # benchmarks only: 1/0 turns thinking on/off for one run
        data.setdefault("llm", {})["think"] = t.lower() in ("1", "true", "on")
    return PersonaConfig.model_validate(data)


def load_personality(cfg: PersonaConfig) -> str:
    p = ROOT / cfg.personality_file
    if not p.exists():
        p = ROOT / "config" / "personality.example.yaml"
    data = yaml.safe_load(p.read_text()) or {}
    return str(data.get("system_prompt", "")).strip()
