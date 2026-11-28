"""Document helper: NOT part of the public build. These stand-ins keep the rest of the code working with the helper switched off."""
USERS = ()
FOLDER = ""
class Drafts:
    def __init__(self, *a, **k): pass
    def pending(self, user): return None
    def __getattr__(self, name): return lambda *a, **k: None
def wants(text, speaker=None): return None
def page(html): return html
def build(*a, **k): return None
def upload(*a, **k): return None
def drive_name(d): return ""
