# System Architecture & Trading Rules

## 1. Overview
- **Goal:** Solo Python quantitative share trading application.
- **Core Stack:** Python, pytest, Pandas/NumPy.

## 2. Data & Broker Integration
- *Data Source:* [TBD - update when chosen]
- *Broker API:* [TBD - update when chosen]

## 3. Risk & Execution Guardrails
- No look-ahead bias in signal or indicator calculations.
- Explicit handling for missing bars (`NaN`), zero-volume bars, and market gaps.
- All live execution logic must pass `pytest` unit tests and paper-trading validation first.
