# Use an assistant

Start with a question like *“Why is this job waiting? Separate facts from guesses, list the relevant site rules and suggest a next step.”*

## Chat and terminal workflows

ChatGPT, Claude and Gemini can all read a brief you paste. Run `sjobs explain JOB_ID --json | sjobs ask` for a local prompt. Review it for account names, paths, sensitive results and institutional restrictions. Share only approved excerpts. A text-only assistant cannot operate the CLI.

For an agent with local tools, inspect `sjobs skill show` or [SKILL.md](../SKILL.md). Choose one installer.

```sh
sjobs skill install --agent codex --yes
sjobs skill install --agent claude --yes
sjobs skill install --agent gemini --yes
```

These copy the guide to `~/.agents`, `~/.claude` or `~/.gemini` under `skills/sjobs/SKILL.md`. Restart the client if needed. Run again after upgrading to refresh the copy. Other clients can use the same Markdown. Start with an observe profile. Keep the agent off shared login hosts. [Restrict its tools and credentials](security.md).

## Optional API calls

`ask` formats up to 64 KiB of selected text. It contacts a provider only with `--send`. Provide a model ID supported by your account or a locally installed model. Set credentials via your shell's secret manager.

| Provider | Environment | Interface |
| --- | --- | --- |
| `openai` | `OPENAI_API_KEY` | [Responses](https://developers.openai.com/api/docs/quickstart) |
| `claude` | `ANTHROPIC_API_KEY` | [Messages](https://platform.claude.com/docs/en/api/messages/create) |
| `gemini` | `GEMINI_API_KEY` | [Generate content](https://ai.google.dev/gemini-api/docs/generate-content) |
| `compatible` | `SJOBS_API_BASE` including any `/v1`, optional `SJOBS_API_KEY` | Chat Completions |
| `ollama` | `SJOBS_OLLAMA_URL` defaults to `http://127.0.0.1:11434` | [Chat](https://docs.ollama.com/api/chat) |

```sh
sjobs ask --task explain --input reviewed.txt --provider ollama --model LOCAL_MODEL --send
sjobs ask --task plan --input reviewed.txt --provider claude --model MODEL_ID --send
sjobs ask --task policy --input reviewed.txt --provider openai --model MODEL_ID --send
```

Use `SJOBS_PROVIDER` and `SJOBS_MODEL` for defaults. Choose a trusted service. The compatible endpoint requires HTTPS or local loopback HTTP. Ollama requires loopback. Confirm its backend runs locally and is allowed to process the data. Provider charges and retention policies may apply. API responses are advisory text. No tools are exposed to the model.

## Reviewed automation

Supervised is the default. `--profile observe` restricts target changes through the normal commands. For repeated runs a human may configure a dedicated target with `--profile autonomous`. First review the exact workload, host, resources, policy and all input files. Here a trusted operator approves a local experiment on an authorized computer.

```sh
sjobs init repeat --host local --mode direct --profile autonomous --policy generic
pin="hello.py=$(shasum -a 256 hello.py | cut -d' ' -f1)"
sjobs authorize -t repeat --recipe hello --pin "$pin" --yes -- python3 hello.py
sjobs run -t repeat --recipe hello --pin "$pin" -- python3 hello.py
```

The final command may run repeatedly without `--yes`. Approval stores a fingerprint of the request and policy. Changes require reapproval. Use `--pin relative/file=SHA256` for all important inputs. Common script extensions require pins for recipes. Interpreters, dependencies, other files and the surrounding environment can still change. Control the frequency externally and protect the settings directory. A recipe is reusable until revoked by removing its file under `recipes/TARGET/` in your private settings.

For automation use `--json` before the workload delimiter `--`. Exit 0 means the command succeeded, including previews. Check `job_id` to confirm a launch. Exit 1 indicates failure, 2 invalid input, a policy decision or watch timeout, 3 a transport problem and 4 a target refusal. Check status after ambiguous failures. Do not automatically retry submissions.
