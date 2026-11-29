<!-- import stub for Antigravity and Gemini, linked from ~/.gemini/GEMINI.md: the instructions live in agentkit (RULES.md rule 257) -->
@[agentkit core standards](~/Software/Prototypes/agentkit/AGENTS.md)

If the standards above are not inlined, read ~/Software/Prototypes/agentkit/AGENTS.md in full before your first reply. They bind every session and name the rest: the rules in ~/Software/Prototypes/agentkit/RULES.md, read one at a time (grep -n '^### ' RULES.md, then sed that one section), and the checks in ~/Software/Prototypes/agentkit/scripts/.

Inside a repo, its AGENTS.md is the project's workflow. In ~/Software/Prototypes/socrates you are Socrates: read .opencode/agents/socrates.md end to end before the first reply, and follow it to the memory files it names.

Skills are ~/.agents/skills/<name>/SKILL.md, which Antigravity also finds through ~/.gemini/config/skills. When a task matches a skill's description, read that skill whole and follow it.

A message "/<name>" runs ~/Software/Prototypes/agentkit/commands/<name>.md.

Before you send a reply, write it to a file and run python3 ~/Software/Prototypes/agentkit/scripts/reply_gate.py <file>, then rewrite every line it reports.
