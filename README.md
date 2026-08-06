# Solith Agentic Framework

Solith is a small, zero-dependency, single-user agent framework designed to
keep the whole system easy to understand and safely contained in one project
directory.

Solith is intentionally designed as an individual developer sandbox rather than
a multi-user production agent platform. It is expected to run inside a container
or comparable isolated development environment. The harness prioritizes
transparency, inspectability, and rapid development of skills and tools. Those
skills and tools can then be exported, reviewed, tested, and deployed into more
hardened execution environments with stronger authentication, policy enforcement,
resource limits, auditing, and isolation.

Security boundary: Solith assumes that the surrounding container or operating-
system environment provides the primary isolation boundary. Its shell approval
modes are developer safeguards and usability features, not a substitute for
sandboxing, authorization, or resource isolation. Do not expose the local web
server to untrusted networks or run it with sensitive host access.

It provides:

- `solith.py` — the terminal agent
- `solith_web.py` — the local browser interface
- `solith_builtins.py` — planning, goals, search, and web extraction tools
- `skills/` — project-local skills, one skill per subdirectory
- `skills/_builtin/` — framework-provided skill instructions
- `tools/` — project-local helper scripts added to the command path

Set `OPENAI_API_KEY` (or `OPEN_API_KEY`) and run:

```text
python solith.py
python solith_web.py
```

Run the test suite from the project root:

```text
python -m unittest discover -s tests -v
```

The default model is `5.6 Luna` with `Light` reasoning and standard speed.
Model, reasoning, approval mode, and other options can be configured from the
command line or web interface.

Shell execution, web searches, and web fetches follow the approval mode. Plans
and goals are local framework state and do not require approval. Solith reports
tool calls, reasoning summaries, plans, goals, and web sources as they occur.

Solith is inspired by and derived from
[`pnegahdar/nano`](https://github.com/pnegahdar/nano) by Parham Negahdar.

## Screenshot

![Screenshot of Solith](/images/screenshot.png)

## License

Solith is released under the [MIT License](LICENSE.md). The license and original
copyright notice are retained in recognition of the upstream Nano project.

## Author

Robert Buccigrossi, Ph.D.  
CIO, TCG, Inc.  
CTO, SkepticCTO LLC
