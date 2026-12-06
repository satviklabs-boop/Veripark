"""VerifyPerk - an AI-assisted test accelerator for a banking rules engine.

Public surface:

    from verifyperk.spec import load_spec
    from verifyperk.engine import evaluate
    from verifyperk.generator import generate_cases
    from verifyperk.runner import run_suite

Everything is stdlib-only so the project runs in under a minute on a clean
machine. The optional LLM generator talks to any OpenAI-compatible endpoint
and degrades gracefully to the deterministic generator when unavailable.
"""

__version__ = "0.1.0"
