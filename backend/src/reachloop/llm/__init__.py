"""The model gateway: every language-model call goes through it.

It enforces timeouts, retries, fallbacks and token budgets, prices every request, and traces
it. Model ids, prices and limits come from models.yaml, so swapping a model is a registry
change gated by the regression evaluation, not a code change.
"""
