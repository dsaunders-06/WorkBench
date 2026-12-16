# Project Rules: Python Quantitative Trading App

## Memory & Documentation (LLM Wiki)
- Always read `wiki/index.md` before planning or writing any code.
- Whenever you add or modify trading strategies, data pipelines, or risk rules, update the relevant markdown pages in `wiki/` and log the entry in `wiki/index.md`.
- Whenever you choose a quantitative formula, statistical test, or trading algorithm, explain how it works and why it was chosen in plain English inside the relevant `wiki/` page.


## Coding & Quantitative Standards (For Builder)
- Use `pytest` for all mathematical, indicator, and execution logic. Write failing tests BEFORE writing implementation code (TDD).
- Explicitly guard against quantitative pitfalls:
  - Look-ahead bias (never use future bar data in current bar calculations)
  - Survivorship bias and missing/NaN bar handling
  - Division-by-zero on flat market days or zero-volume bars
  - Broker API timeouts, rate limits, and partial fills
- Keep Python modules clean, flat, and easy to read. Do not over-engineer classes or abstractions.

## Audit Standards (For Independent Reviewer)
- When asked to audit code, operate in read-only review mode.
- Focus strictly on logic bugs, look-ahead bias, silent math errors, and weak `pytest` assertions. Do not rewrite working code for style preferences.
