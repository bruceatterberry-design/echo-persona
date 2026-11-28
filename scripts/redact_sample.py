#!/usr/bin/env python3
"""Make a REDACTED conversation sample that is safe to show an outside (hosted) assistant.

Everything reads/writes locally. Source: data/memory.sqlite (opened read-only). Steps per turn:
  1. known names (entities + aliases) -> [PERSON1] / [PET1] / [PLACE1] ...; phones, e-mails, URLs, long numbers, street-like text -> tags
  2. the tower's local model (Ollama on the LAN) removes anything else that could identify a person (names, employer, school,
     address, health details, ages) and replaces it with a generic tag; nothing else may change
  3. a conservative last pass: every capitalised word in the middle of a sentence that is not on a short allow-list becomes [NAME]
  4. a leak check: no known name or alias may remain; if one does, the file is NOT written.
Output: data/eval/redacted-sample.txt (gitignored under data/). Speakers become USER_A / USER_B / ECHO.
Usage: scripts/redact_sample.py [--windows 3] [--size 40] [--host http://192.168.0.10:11434] [--model qwen3.5:9b]
"""
import argparse, json, os, re, sqlite3, sys, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALLOW = {"I", "I'm", "I'd", "I'll", "I've", "Echo", "OK", "Okay", "Yes", "No", "Well", "So", "Oh", "Um", "Uh", "Hmm", "Ah", "Hey", "Hi", "Hello",
         "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "January", "February", "March", "April", "May", "June",
         "July", "August", "September", "October", "November", "December", "God", "The", "A", "And", "But", "That", "It", "What", "How", "Why"}


def known_names(c):
    names = {}
    for r in c.execute("select id,type,name from entities"):
        names[r[2]] = r[1]
    for r in c.execute("select e.type,a.alias from aliases a join entities e on e.id=a.entity_id"):
        names[r[1]] = r[0]
    return {n: t for n, t in names.items() if n and len(n) >= 2 and n.lower() not in ("echo", "echo")}   # the AI's own name is not private


def stage1(text, names, tags):
    for n in sorted(names, key=len, reverse=True):
        tag = {"person": "PERSON", "pet": "PET", "cat": "PET", "place": "PLACE"}.get(names[n], "ENTITY")
        key = (tag, n.lower())
        tags.setdefault(key, f"[{tag}{sum(1 for k in tags if k[0] == tag) + 1}]")
        text = re.sub(r"(?<!\w)" + re.escape(n) + r"(?!\w)", tags[key], text, flags=re.I)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "[EMAIL]", text)
    text = re.sub(r"https?://\S+|www\.\S+", "[URL]", text)
    text = re.sub(r"\+?\d[\d\s().-]{6,}\d", "[NUMBER]", text)
    text = re.sub(r"\b\d{1,5}\s+[A-Z][a-z]+\s+(?:Street|St|Road|Rd|Ave|Avenue|Lane|Ln|Drive|Dr|Court|Ct|Blvd)\b", "[ADDRESS]", text)
    return text


def stage2(text, host, model):
    if not text.strip():
        return text
    prompt = ("Rewrite the text below, changing ONLY words that could identify a real person: names, nicknames, employers, schools, towns, "
              "street names, ages, diagnoses or medications. Replace each with a generic tag like [PERSON], [PLACE], [ORG], [AGE], [HEALTH]. "
              "Keep every other word exactly as written, keep tags already present, add nothing, explain nothing. Output only the rewritten text.\n\nTEXT:\n" + text)
    body = {"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False, "think": False,
            "options": {"temperature": 0, "num_ctx": 4096}}
    req = urllib.request.Request(host + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    out = json.loads(urllib.request.urlopen(req, timeout=300).read())["message"]["content"].strip()
    return out if out and len(out) < len(text) * 2 + 40 else text


def stage3(text):
    def fix(m):
        w = m.group(2)
        return m.group(1) + (w if w in ALLOW or w.upper() == w else "[NAME]")
    return re.sub(r"((?<![.!?]\s)(?<![\n\[])\b)([A-Z][a-z']+)", lambda m: fix(m) if m.start() > 0 and not re.search(r"[.!?]\s*$|^\s*$", text[:m.start()]) else m.group(0), text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--windows", type=int, default=3); ap.add_argument("--size", type=int, default=40)
    ap.add_argument("--host", default="http://192.168.0.10:11434"); ap.add_argument("--model", default="qwen3.5:9b")
    a = ap.parse_args()
    c = sqlite3.connect("file:" + os.path.join(ROOT, "data/memory.sqlite") + "?mode=ro", uri=True)
    names = known_names(c)
    total = c.execute("select count(*) from turns").fetchone()[0]
    rows = c.execute("select id,role,content,speaker from turns order by id").fetchall()
    step = max(a.size, (total - a.size) // max(1, a.windows))
    picks = [rows[max(0, total - a.size - i * step): total - i * step] for i in range(a.windows)][::-1]
    spk, tags, out = {}, {}, []
    for w, win in enumerate(picks, 1):
        out.append(f"===== WINDOW {w} =====")
        for tid, role, content, who in win:
            label = "ECHO" if role == "assistant" else "USER_" + "AB"[spk.setdefault(who or "?", len(spk) % 2)]
            t = stage1(content or "", names, tags)
            try:
                t = stage2(t, a.host, a.model)
            except Exception as e:
                print("tower pass failed:", type(e).__name__, file=sys.stderr); sys.exit(2)
            out.append(f"{label}: {stage3(t)}")
    text = "\n".join(out)
    low = text.lower()
    leaks = [n for n in names if len(n) >= 3 and re.search(r"(?<!\w)" + re.escape(n.lower()) + r"(?!\w)", low)]
    if leaks:
        print(f"LEAK CHECK FAILED: {len(leaks)} known name(s) remain (lengths {[len(n) for n in leaks]}, types {[names[n] for n in leaks]}); nothing written", file=sys.stderr); sys.exit(3)
    dest = os.path.join(ROOT, "data/eval/redacted-sample.txt")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    open(dest, "w").write(text + "\n")
    print(f"wrote {dest}: {len(out)} lines, {len(names)} known names checked, leak check passed")


if __name__ == "__main__":
    main()
