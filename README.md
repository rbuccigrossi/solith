# Solith Agentic Framework

Solith is a small, zero-dependency, single-user agent framework designed to
keep the whole system easy to understand and safely contained in one project
directory.

It provides:

- `solith.py` — the terminal agent
- `solith_web.py` — the local browser interface
- `skills/` — project-local skills, one skill per subdirectory
- `tools/` — project-local helper scripts added to the command path

Set `OPENAI_API_KEY` (or `OPEN_API_KEY`) and run:

```text
python solith.py
python solith_web.py
```

The default model is `5.6 Luna` with `Light` reasoning and standard speed.
Model, reasoning, approval mode, and other options can be configured from the
command line or web interface.

Solith is inspired by and derived from
[`pnegahdar/nano`](https://github.com/pnegahdar/nano). Please retain the
upstream attribution and applicable license notices when redistributing it.
