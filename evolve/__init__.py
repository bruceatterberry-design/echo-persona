"""Echo Evolve: Cognitive Development Engine (engine side). Stage 1 = foundation only.

Runs inside the Echo repo (a NewTricks plugin is a 30 s sandbox and cannot hold this). The thin plugin `echo-evolve` only shows status.
Nothing here touches the reasoning path (core/llm.py, prompts, memory writes). Modules that are not built say so (evolve/modules.py).
"""
VERSION = "0.1.0"
