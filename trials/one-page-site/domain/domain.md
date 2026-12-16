# Domain: trial

A sandbox for trying Ground Control. It holds one throwaway project whose
work never leaves this machine. Delete the domain, the project's work
repo and its task clones once the try-out is over.

## Conventions (true for every project here)

- Nothing here is pushed anywhere: every project declares `push_home: none`.
- No secrets in any work repo. The only credential in this domain is the
  container token in this domain's `.env`, which git ignores.
- Small, readable changes over clever ones. A reviewer should be able to
  read the whole diff in a few minutes.
