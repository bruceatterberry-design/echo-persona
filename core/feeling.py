"""Feeling, Stage 1 (Orion brain model): a prediction before each turn, and the error when the turn arrives.

This is bookkeeping built on ideas from neuroscience; it does not claim or imply experience.

What it does: before the person speaks, Echo predicts three things about their next message from the conversation so far:
  intent   - what kind of message it will be (question, acknowledgement, emotional_disclosure, … : core/dialogue.py's labels)
  topic    - whether it stays on the current topic
  correction - whether it corrects something
When the message arrives, the error is 1 - P(what actually happened) for each. A surprise is a large error. The raw retrieval
gap (1 - the best memory similarity, memory/grounding.py) rides along as a second kind of error.

Method: transition counts conditioned on the previous message's main intent, blended with overall frequencies in proportion
to the evidence behind each row (so thin data does not make it worse than "what is most common"), Laplace-smoothed. Rules and counting only: no
model call, no network, no timer. A prediction is never exactly 0 or 1, so an error is never exactly 1 or 0.

Stage 2 adds the Precision Ledger (class Ledger): one weight in [0.1, 0.9] per source (edim_intents, metacog, retrieval, entities,
grounding), starting at 0.5 and moving +/-0.05 each time that source is scored right or wrong against what happened next. Precision
is the weight given to a prediction error: how much that source should be trusted right now. Same honesty: bookkeeping built on
ideas from neuroscience (acetylcholine and precision, Yu & Dayan 2005); it does not claim or imply experience.

What it is not: it advises nothing yet (Stage 1 records and displays only), writes no reply, writes nothing to memory, and its
failure never breaks a turn (core/edim_link.py wraps every call). Records hold numbers and labels, never conversation text; each
carries its confidence and the rule that produced it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

INTENTS = ["acknowledgement", "clarification", "closing", "confirmation", "correction", "disagreement", "emotional_disclosure",
           "follow_up", "humor", "information_sharing", "question", "request", "speculation", "topic_change", "topic_return",
           "none"]
START = "start"
ALPHA = 1.0               # Laplace smoothing: every possibility keeps some probability
RULE = "interpolated_bigram_v2"
BLEND_K = 4.0            # how much evidence the previous-message row needs before it outweighs the overall frequencies
RING = 60
MIN_TURNS = 10            # below this the prediction is mostly the prior: its confidence says so
SAVE_MAX_ROWS = 40


def dominant(intents: list[dict]) -> str:
    """The main intent of a message (highest confidence; 'none' when there is none)."""
    best = max(intents or [], key=lambda i: i.get("conf", 0), default=None)
    return best["type"] if best and best.get("type") in INTENTS else "none"


@dataclass
class Prediction:
    prev: str
    intent: dict[str, float]          # P(next intent)
    p_stay: float                     # P(next message stays on the topic)
    p_correction: float
    confidence: float                 # how much evidence the prediction rests on (0 = none, 1 = plenty)

    def top(self, n: int = 3) -> dict[str, float]:
        return {k: round(v, 3) for k, v in sorted(self.intent.items(), key=lambda kv: -kv[1])[:n]}


@dataclass
class Record:
    turn: int
    prev: str
    predicted: dict[str, float]
    actual: str
    p_actual: float
    error: float                      # = error_intent, the headline number
    error_topic: float
    error_correction: float
    retrieval_gap: float | None
    confidence: float
    rule: str = RULE

    def as_dict(self) -> dict:
        d = self.__dict__.copy()
        d["retrieval_gap"] = None if d["retrieval_gap"] is None else round(d["retrieval_gap"], 3)
        for k in ("p_actual", "error", "error_topic", "error_correction", "confidence"):
            d[k] = round(d[k], 3)
        return d


class Predictor:
    """Counts of what followed what. Conditioned on the previous message's main intent."""

    def __init__(self, data: dict | None = None):
        d = data or {}
        self.next: dict[str, dict[str, float]] = d.get("next", {})      # prev → intent → count
        self.stay: dict[str, list[float]] = d.get("stay", {})           # prev → [stayed, left]
        self.corr: dict[str, list[float]] = d.get("corr", {})           # prev → [corrected, not]
        self.n = int(d.get("n", 0))
        self.uni: dict[str, float] = d.get("uni", {})                   # intent → count, whatever came before

    def predict(self, prev: str) -> Prediction:
        row = self.next.get(prev, {})
        # Blend (replay on 172 real turns: the plain conditional row lost to "most common so far" because the data is thin):
        # the row counts as much as the evidence behind it, the rest comes from overall frequencies.
        utot = sum(self.uni.values()) + ALPHA * len(INTENTS)
        overall = {k: (self.uni.get(k, 0.0) + ALPHA) / utot for k in INTENTS}
        rtot = sum(row.values())
        lam = rtot / (rtot + BLEND_K)
        conditional = {k: (row.get(k, 0.0) + ALPHA) / (rtot + ALPHA * len(INTENTS)) for k in INTENTS}
        intent = {k: lam * conditional[k] + (1 - lam) * overall[k] for k in INTENTS}
        s = self.stay.get(prev, [0.0, 0.0])
        c = self.corr.get(prev, [0.0, 0.0])
        p_stay = (s[0] + ALPHA) / (s[0] + s[1] + 2 * ALPHA)
        p_corr = (c[0] + ALPHA) / (c[0] + c[1] + 2 * ALPHA)
        conf = 1 - math.exp(-sum(row.values()) / MIN_TURNS)
        return Prediction(prev, intent, p_stay, p_corr, round(conf, 3))

    def learn(self, prev: str, actual: str, stayed: bool, corrected: bool) -> None:
        self.next.setdefault(prev, {})
        self.next[prev][actual] = self.next[prev].get(actual, 0.0) + 1
        s = self.stay.setdefault(prev, [0.0, 0.0])
        s[0 if stayed else 1] += 1
        c = self.corr.setdefault(prev, [0.0, 0.0])
        c[0 if corrected else 1] += 1
        self.uni[actual] = self.uni.get(actual, 0.0) + 1
        self.n += 1

    def to_dict(self) -> dict:
        return {"next": self.next, "stay": self.stay, "corr": self.corr, "uni": self.uni, "n": self.n}


# ---------------------------------------------------------------- Stage 2: the precision ledger
SOURCES = ("edim_intents", "metacog", "retrieval", "entities", "grounding")
P_MIN, P_MAX, P_START, STEP = 0.1, 0.9, 0.5, 0.05
HEDGE_BELOW, INTERRUPT_ABOVE = 0.3, 0.7
METACOG_CHECKS = ("date_check", "claim_done", "self_model")    # turn hints that mean a deterministic check spoke
Z_FULL = 4.0                                                    # a similarity this many spreads above the rest counts as full


class Ledger:
    """Precision per source. record() moves a weight +/-STEP (clamped); a source that did not contribute is not touched.
    Loading never raises: anything wrong with the saved section means every source starts again at 0.5."""

    def __init__(self, data: dict | None = None):
        self.s: dict[str, dict] = {k: {"precision": P_START, "n": 0, "right": 0, "wrong": 0} for k in SOURCES}
        self.degraded = False
        self._load(data)

    def _load(self, data) -> None:
        try:
            if not isinstance(data, dict) or data.get("version") != 1:
                self.degraded = data is not None
                return
            src = data.get("sources", {})
            out = {}
            for k in SOURCES:
                v = src.get(k, {})
                p, n, r, w = float(v["precision"]), int(v["n"]), int(v["right"]), int(v["wrong"])
                if not (P_MIN - 1e-9 <= p <= P_MAX + 1e-9) or min(n, r, w) < 0 or r + w != n:
                    raise ValueError("bad counters")
                out[k] = {"precision": round(p, 4), "n": n, "right": r, "wrong": w}
            self.s = out
        except Exception:  # noqa: BLE001  never raises: all-0.5
            self.s = {k: {"precision": P_START, "n": 0, "right": 0, "wrong": 0} for k in SOURCES}
            self.degraded = True

    def record(self, source: str, correct: bool) -> bool:
        e = self.s.get(source)
        if e is None:
            return False
        e["precision"] = round(min(P_MAX, max(P_MIN, e["precision"] + (STEP if correct else -STEP))), 4)
        e["n"] += 1
        e["right" if correct else "wrong"] += 1
        return True

    def weight(self, source: str) -> float:
        e = self.s.get(source)
        return e["precision"] if e else P_START

    @staticmethod
    def z_norm(z: float | None) -> float:
        return 0.5 if z is None else max(0.0, min(1.0, float(z) / Z_FULL))

    def weight_z(self, source: str, z: float | None) -> float:
        """Per-hit weight: the source's precision x (0.5 + 0.5 x how far above the rest this similarity stands)."""
        return round(self.weight(source) * (0.5 + 0.5 * self.z_norm(z)), 4)

    def weight_hit(self, hit, source: str = "retrieval") -> float:
        return self.weight_z(source, getattr(hit, "z", None))

    def low(self, source: str) -> bool:
        return self.weight(source) < HEDGE_BELOW

    @staticmethod
    def interrupt_worthy(precision: float) -> bool:
        """A contradiction against something held with precision above 0.7 is worth interrupting over (the monitor that
        acts on this is Stage 10; here it is only the rule). Never vetoes a reply alone."""
        return precision > INTERRUPT_ABOVE

    def snapshot(self) -> dict:
        return {"version": 1, "sources": {k: dict(v) for k, v in self.s.items()}}

    to_dict = snapshot

    def brief(self) -> dict:
        """For the turn record: the five weights and how many scores each has."""
        return {k: [v["precision"], v["n"]] for k, v in self.s.items()}

    def mean(self) -> float:
        return round(sum(v["precision"] for v in self.s.values()) / len(self.s), 3)


class Feeling:
    def __init__(self, data: dict | None = None, ledger: "Ledger | None" = None):
        d = data if isinstance(data, dict) else {}   # a damaged section means "start fresh", never an error
        self.ledger = ledger if ledger is not None else Ledger()
        self.pending: dict | None = None      # what the last reply used (memories, label, checks): scored by the NEXT message
        self.scored: list[str] = []           # which sources were scored this turn (for the record)
        try:
            self.pred = Predictor(d.get("predictor"))
            self.prev: str = d.get("prev", START) if d.get("prev", START) in INTENTS + [START] else START
            self.prev_thread: str | None = d.get("prev_thread") if isinstance(d.get("prev_thread"), (str, type(None))) else None
            self.records: list[dict] = [r for r in list(d.get("records", []))[-RING:] if isinstance(r, dict)]
            if not all(isinstance(v, dict) for v in self.pred.next.values()):
                raise ValueError("bad counts")
        except Exception:  # noqa: BLE001
            self.pred, self.prev, self.prev_thread, self.records = Predictor(), START, None, []
        self.last: Record | None = None

    def note_reply(self, memory_ids: list[int], label: str | None, hints: list[str]) -> None:
        """What the reply that was just sent leaned on. The next message decides whether that held up."""
        checks = [h for h in hints or [] if h in METACOG_CHECKS]
        self.pending = {"mem": bool(memory_ids), "label": label, "checks": bool(checks)}

    def score_outcome(self, kinds: set, superseded: bool, p: "Prediction", actual: str, stayed: bool, corrected: bool) -> list[str]:
        """Update the ledger from what this message shows about the last reply and about the prediction made for it."""
        L, hit = self.ledger, []
        # edim_intents: the prediction made for this message
        top = max(p.intent, key=p.intent.get)
        if L.record("edim_intents", top == actual):
            hit.append("edim_intents")
        if L.record("edim_intents", (stayed == (p.p_stay >= 0.5)) and not (corrected and p.p_correction < 0.5)):
            hit.append("edim_intents")
        pend, self.pending = self.pending, None
        if pend:
            label = pend.get("label")
            if pend["mem"] and (corrected or label in ("known", "believed")):
                if L.record("retrieval", not corrected):          # a memory was used: was it corrected? (right only when it was stated with a sure label)
                    hit.append("retrieval")
            if label in ("known", "believed"):
                if L.record("grounding", not corrected):
                    hit.append("grounding")
            elif label == "inferred" and corrected:
                if L.record("grounding", True):                   # I hedged, and the hedge was right
                    hit.append("grounding")
            if pend["checks"] and L.record("metacog", not corrected):
                hit.append("metacog")
            if pend["mem"] and "confirmation" in kinds and L.record("entities", True):   # the owner confirmed what I said from memory
                hit.append("entities")
        if superseded and L.record("entities", False):             # a fact I held was replaced by a correction
            hit.append("entities")
        return hit

    def observe(self, turn: int, intents: list[dict], thread: str | None, superseded: bool = False) -> Record:
        """One message arrived: the error against the prediction made from the previous one, then learn."""
        p = self.pred.predict(self.prev)
        actual = dominant(intents)
        kinds = {i.get("type") for i in intents or []}
        stayed = (thread is not None and thread == self.prev_thread and "topic_change" not in kinds) if self.prev_thread else True
        corrected = "correction" in kinds
        p_act = p.intent[actual]
        rec = Record(turn=turn, prev=self.prev, predicted=p.top(), actual=actual, p_actual=p_act, error=1 - p_act,
                     error_topic=1 - (p.p_stay if stayed else 1 - p.p_stay),
                     error_correction=1 - (p.p_correction if corrected else 1 - p.p_correction),
                     retrieval_gap=None, confidence=p.confidence)
        self.scored = self.score_outcome(kinds, superseded, p, actual, stayed, corrected)
        self.pred.learn(self.prev, actual, stayed, corrected)
        self.prev, self.prev_thread, self.last = actual, thread, rec
        self.records = (self.records + [rec.as_dict()])[-RING:]
        return rec

    def set_retrieval_gap(self, gap: float | None) -> None:
        """The raw gap (1 - best memory similarity) for the reply to the latest message; kept next to its error."""
        if self.last is None or gap is None:
            return
        self.last.retrieval_gap = max(0.0, min(1.0, float(gap)))
        if self.records:
            self.records[-1]["retrieval_gap"] = round(self.last.retrieval_gap, 3)

    def to_dict(self) -> dict:
        return {"v": 1, "predictor": self.pred.to_dict(), "prev": self.prev, "prev_thread": self.prev_thread,
                "records": self.records[-SAVE_MAX_ROWS:]}

    def report(self) -> dict:
        errs = [r["error"] for r in self.records]
        return {"turns_learned": self.pred.n, "recent_records": len(self.records),
                "mean_error": round(sum(errs) / len(errs), 3) if errs else None,
                "last": self.last.as_dict() if self.last else None, "rule": RULE,
                "precision": self.ledger.snapshot(), "scored_last_turn": list(self.scored)}
