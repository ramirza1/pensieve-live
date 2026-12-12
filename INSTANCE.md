# Rehan's Pensieve (personal instance)

This repo is my own copy of [pensieve-project-template](https://github.com/ramirza1/pensieve-project-template).
Code changes are made in the template; this repo pulls them in.

- **My settings:** `config.local.yaml` (vault path, taxonomy file, migration choices)
- **My buckets/subtopics:** `taxonomy.local.csv`
- **My notes:** the private `pensieve-vault` repo (Obsidian), not here

## Getting template updates

One-time setup:

    git remote add upstream https://github.com/ramirza1/pensieve-project-template.git

Then, whenever the template changes:

    git pull upstream main
    git push

## Branches

- `main`: the old Streamlit app (still deployed) until the Phase 2 cutover
- `v2`: the new setup (vault, form, and later the static search site)
