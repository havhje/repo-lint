# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

## Before exploring, read these

- **`GLOSSARY.md`** at the repo root.
- **`docs/adr/`**: read any ADRs that touch the area you're about to work in.

If `docs/adr/` is empty or does not exist yet, **proceed silently**. Create ADRs lazily via `/domain-modeling` only when hard-to-reverse or surprising architectural trade-offs arise.

## File structure

Single-context repo:

```
/
├── GLOSSARY.md
├── docs/
│   ├── adr/
│   └── agents/
└── src/
```

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, diagnostic message, config key, test name, or refactor proposal), use the term as defined in `GLOSSARY.md`. Do not drift to synonyms the glossary explicitly avoids.

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-XXXX (<topic>), but worth reopening because…_
