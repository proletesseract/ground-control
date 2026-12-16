# Trials

Ready-made first runs for `/gc-setup`. Each trial is a complete, small
piece of work that a newcomer takes through plan, build and review in one
sitting, making real decisions on the way. The files here are copied as
they are; the setup agent writes none of them.

Each trial is a folder with:

| Path | What it becomes |
|---|---|
| `domain/domain.md`, `domain/policy.yaml` | the trial domain, via `gc create <domain>` |
| `project/project.md`, `project/playbooks/README.md` | the trial project, via `gc create <domain>/<project>` |
| `work-repo/` | the starting contents of the throwaway work repo (one commit) |
| `brief.md` | the first task's brief, via `gc new <project> <slug> --brief` |

`project/project.md` names its work repo as `~/gc-trial`; setup changes
that one line if the operator picks another path. Nothing else is edited.

To add a trial (a back-end service, a CLI, …), add a folder with the same
shape and list it in `.claude/skills/gc-setup/SKILL.md`, step 5. Once
there is more than one, setup asks which trial (a numbered choice)
BEFORE creating anything: each trial brings its own domain and project
files, so the choice decides what gets created.
