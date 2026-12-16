---
work_repo: ~/gc-trial
push_home: none
---
# Project: demo

A one-page website, built to try out Ground Control. The deliverable is a
single static page in the work repo: `index.html`, plus `style.css` if the
design wants one. The operator decides what the site is for and how it
looks; the pipeline's job is to put real choices in front of them and
build the one they pick.

## Repo

- `~/gc-trial`: the work repo. A plain git repo with one commit and no
  remote; tasks write here, on a task branch in their own clone.

## Build / test

- No build step and no package installs. The page is opened straight
  from disk (`file://`), so it must work with no server and no network:
  no CDN links, no web fonts fetched at load, no external scripts.
- There is no test runner. Build verifies by reading the finished files
  against the brief's acceptance list: well-formed HTML, every section
  the plan agreed, nothing that reaches the network.
- The operator's try-out at review is opening `index.html` in a browser.
  On Windows with WSL2: `explorer.exe .` in the task's clone opens the
  folder, or paste its `\\wsl.localhost\<distro>\home\...` path into
  Explorer.

## Conventions

- Hand-written HTML and CSS, readable by someone new to the web. No
  frameworks. A little JavaScript only if the chosen design truly needs it.
- Accessible by default: real headings in order, alt text, enough
  contrast, usable at phone width and desktop width.
