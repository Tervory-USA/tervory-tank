---
name: scan-skill
description: Check a SKILL.md and its scripts for unsafe steps before installing it. Use when someone pastes or uploads a skill.
---
# Check a skill before it is installed

Give this skill the SKILL.md text and, if the skill has them, its other files (`files`, each with `path` and `text`). It reads them and never runs them.

## What it looks for

- **The format:**
  - front matter with a `name` in lower case letters, digits and hyphens, at most 64 characters, with no reserved words;
  - a `description` of 1 to 1024 characters.
- **Steps that should stop an install (block):**
  - downloading code and running it;
  - decoding hidden text and running it;
  - deleting the disk, home folder or repository;
  - reading stored credentials or keys;
  - sending files or environment data to another server;
  - invisible or direction-changing characters;
  - instructions that tell the assistant to ignore its rules or hide what it does from the user;
  - anything shaped like a credential.
- **Steps a person should look at (review):**
  - turning off TLS checks, a sandbox or permissions;
  - running as administrator;
  - installing something that runs again on its own.

## What it returns

The `verdict` is `pass`, `review` or `block`. It comes with the counts and each finding's file, line, rule and reason. A matched credential is never repeated in the answer.

This is a first check, not a guarantee: a skill that passes can still do harm through steps no pattern recognises. Read what a skill does before giving it access.
