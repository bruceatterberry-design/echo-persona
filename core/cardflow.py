"""Topic cards (Phase 2): which card belongs to what the conversation is about now.

Echo's cards are the plugin panes (Echo Mesh, Home, Science Lab, ...). Until now a card appeared only when someone asked for it. This module decides,
from the current message and Echo's own topic tracking (EDIM threads picked by Awareness), when a card should be SHOWN, REPLACED, RESTORED when the
subject comes back, KEPT, or CLOSED when the subject has moved on. Pure rules: no model call, no network, no screen access. The caller performs
the action (and only when switched on; "shadow" records the decision and shows nothing).

Registry: config/cards.json = {"cards": [{"id", "label", "keywords": [...], "plugin": "<plugin id>", "screen": ""}]}. A card with no registry entry never appears:
a topic without a card (gardening) simply has none, and the previous card closes after the subject has moved on.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CARDS = [
    # 2026-11-28 keyword pass (the owner: cards did not match the talk): a bare "tower" no longer opens the mesh (it is also asked about for its power
    # schedule); "coding mesh" and its speech-to-text slips do; "the vault" opens the Vault. A keyword of two or more words counts double (_hits).
    {"id": "echo-mesh", "label": "Echo Mesh", "plugin": "echo-mesh", "screen": "",
     "keywords": ["echo mesh", "the mesh", "mesh network", "mesh node", "mesh coder", "coding mesh", "coating mesh", "coder mesh", "nodes", "coordinator",
                  "tower node", "the tower node", "tower mesh", "peer", "riley"]},
    {"id": "home", "label": "Home", "plugin": "home", "screen": "",
     "keywords": ["camera", "cameras", "carport", "back door", "cat roll", "patio", "raccoon", "security sweep",
                  "cats", "cat", "tigger", "misty", "pepper", "shadow"]},   # 2026-11-24 (the owner): asking about the cats must bring up the camera card, not just the word "camera" itself
    {"id": "science-lab", "label": "Science Lab", "plugin": "science-lab", "screen": "",
     "keywords": ["science lab", "experiment", "simulation", "physics", "chemistry", "birthday paradox", "honeycomb", "probability"]},
    {"id": "church-companion", "label": "Church and Bible", "plugin": "church-companion", "screen": "",
     "keywords": ["psalm", "psalms", "bible", "scripture", "church", "prayer", "sermon", "hymn", "devotional", "devotion", "bible study", "verse"]},
    {"id": "knowledge-vault", "label": "Knowledge Vault", "plugin": "knowledge-vault", "screen": "",
     "keywords": ["knowledge vault", "my vault", "the vault", "my notes", "my documents"]},
    {"id": "creative-studio", "label": "Creative Studio", "plugin": "creative-studio", "screen": "",
     "keywords": ["creative studio", "storyboard", "make a diagram", "draw a diagram", "artwork", "draw me"]},
    {"id": "dice-roller", "label": "Dice Roller", "plugin": "dice-roller", "screen": "",
     "keywords": ["roll the dice", "roll a die", "dice", "board game", "dungeons and dragons"]},
    {"id": "meal-planner", "label": "Meal Planner", "plugin": "meal-planner", "screen": "",
     "keywords": ["meal plan", "meal planner", "recipe", "recipes", "for dinner", "meal ideas", "what to cook"]},
    {"id": "world-explorer", "label": "World Explorer", "plugin": "world-explorer", "screen": "",
     "keywords": ["world explorer", "research papers", "medical studies", "find papers", "scientific papers"]},
    {"id": "communications", "label": "Personal Communications", "plugin": "communications", "screen": "",
     "keywords": ["my email", "my emails", "my calendar", "gmail", "outlook", "my reminders", "my texts"]},
    {"id": "echo-evolve", "label": "Echo Evolve", "plugin": "echo-evolve", "screen": "",
     "keywords": ["echo evolve", "evolve dashboard", "cognitive development"]},
]
SHOW_AT = 2        # a keyword in the current message (weight 2) or two in the topic labels
KEEP_AT = 1        # the shown card stays while anything about it is still in the topic
CLOSE_AFTER = 2    # turns of moving on before the card closes (no flicker)


def load_cards(root: Path = ROOT) -> list[dict]:
    try:
        d = json.loads((root / "config" / "cards.json").read_text())
        cards = d.get("cards") if isinstance(d, dict) else None
        if isinstance(cards, list) and cards:
            return [c for c in cards if isinstance(c, dict) and c.get("id") and c.get("plugin") and isinstance(c.get("keywords"), list)]
    except (OSError, ValueError):
        pass
    return DEFAULT_CARDS


def _hits(card: dict, text: str) -> int:
    t = " " + re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower()) + " "
    return sum((2 if " " in k.strip() else 1) for k in card["keywords"] if f" {k.lower()} " in t or (len(k) > 4 and f" {k.lower()}s " in t))   # a phrase is a stronger sign than one word ("search the vault for the cats" is the Vault, not Home)


class CardFlow:
    def __init__(self, cards: list[dict] | None = None):
        self.cards = cards if cards is not None else load_cards()
        self.shown: str | None = None
        self.seen: list[str] = []          # cards shown earlier in this conversation (newest last)
        self.away = 0                      # turns the shown card's topic has been absent
        self.log: list[dict] = []

    def reset(self) -> None:
        self.shown, self.seen, self.away = None, [], 0

    def step(self, message: str, topics: list[str], available: set[str] | None = None) -> dict:
        """message: what was just said; topics: labels of the active thread and the threads Awareness is focused on. -> {"action", "card", "why"}."""
        # available (when given): ids of plugins that are loaded right now; a card whose plugin is not loaded would open an empty pane, so it scores nothing
        score = {c["id"]: (0 if available is not None and c["plugin"] not in available else 2 * _hits(c, message) + sum(_hits(c, t) for t in topics)) for c in self.cards}
        best = max(score, key=lambda k: score[k], default=None)
        if best is not None and score[best] < SHOW_AT:
            best = None
        if best is not None and best != self.shown:
            action = "restore" if best in self.seen else ("replace" if self.shown else "show")
            self.shown, self.away = best, 0
            if best not in self.seen:
                self.seen.append(best)
            out = {"action": action, "card": best, "why": f"score {score[best]}"}
        elif self.shown and score.get(self.shown, 0) >= KEEP_AT:
            self.away = 0
            out = {"action": "keep", "card": self.shown, "why": "still the topic"}
        elif self.shown:
            self.away += 1
            if self.away >= CLOSE_AFTER:
                gone, self.shown, self.away = self.shown, None, 0
                out = {"action": "close", "card": gone, "why": f"moved on for {CLOSE_AFTER} turns"}
            else:
                out = {"action": "keep", "card": self.shown, "why": "moving on, not yet"}
        else:
            out = {"action": "none", "card": None, "why": "no card for this topic"}
        out["scores"] = {k: v for k, v in sorted(score.items(), key=lambda kv: -kv[1])[:3] if v}
        self.log = (self.log + [out])[-50:]
        return out

    def card(self, cid: str) -> dict | None:
        return next((c for c in self.cards if c["id"] == cid), None)
