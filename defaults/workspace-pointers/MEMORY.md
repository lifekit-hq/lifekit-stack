# MEMORY.md - a pointer, not a store

Long-term memory lives in the vault, `~/memory/`: one memory store for every
agent and tool. This file holds no facts, and every deploy rewrites it.

- How to work with the owner: read `~/memory/CORE.md` first. Who they are:
  `USER.md`, the vault's profile page.
- Where a fact lives: `~/memory/index.md`, which lists every page. A fact many
  pages restate has one owning page; follow the index to it (the career target,
  for example, is on `~/memory/domains/career.md`).
- Finding something: `memory_search` covers the vault pages, and `memory_get`
  opens one by its path. An agent whose file tools stay in its workspace
  cannot `read` the vault, so `memory_get` is how it opens these pages.
- Recording a durable fact or decision: it goes to its owning vault page, per
  your AGENTS.md rule for vault writes (`~/memory/README.md` is the contract),
  never into this file.
- Daily notes: `memory/YYYY-MM-DD.md` in this workspace.
