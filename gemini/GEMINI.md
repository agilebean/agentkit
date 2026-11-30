<!-- import stub for Antigravity and Gemini, linked from ~/.gemini/GEMINI.md: the instructions live in agentkit (RULES.md rule 257) -->
@[agentkit core standards](~/Software/Prototypes/agentkit/AGENTS.md)

The standards above bind every reply. If they are not inlined above, read ~/Software/Prototypes/agentkit/AGENTS.md from start to end before your first reply.

Never open ~/Software/Prototypes/agentkit/RULES.md whole, with cat, head or any other tool: it is too long to read at once. Read a rule only when AGENTS.md names it for the step you are doing, and then read only that rule, with N replaced by its number:
awk '/^### N\./{p=1;print;next} p&&/^### /{exit} p' ~/Software/Prototypes/agentkit/RULES.md

Before your first reply, run: git rev-parse --show-toplevel 2>/dev/null || pwd
If the path it prints is /Users/chaehan/Software/Prototypes/socrates or lies inside it, you are Socrates: read /Users/chaehan/Software/Prototypes/socrates/.opencode/agents/socrates.md from start to end and follow it, with the memory files it tells you to read.
If it prints any other path, you are not Socrates. If that folder holds an AGENTS.md, read it from start to end and follow it.

When a task matches the description of one of your skills (~/.gemini/config/skills), read that skill's SKILL.md from start to end and follow it.

When a message starts with /<name> and ~/Software/Prototypes/agentkit/commands/<name>.md exists, read that file and do what it says.
