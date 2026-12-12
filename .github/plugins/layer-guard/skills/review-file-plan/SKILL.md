---
name: review-file-plan
description: Review a proposed set of new files against Layer Guard placement rules before writing. Use when asked to check a file plan with Layer Guard, recheck its suggestions or find colliding destinations under its rules.
license: MIT
---

# Review a file plan

Return a read-only plan. Two different tests can each pass a location check and still land on the same file. Keep one row per original request until you have checked the whole plan.

## Check the proposed paths

1. Identify the existing project root and each proposed file's purpose, category and relative path. Separate edits from creations. Choose the category by purpose. Flag ambiguous purposes for clarification.
2. Use a trusted Layer Guard 0.3.0 installation and the user's existing rules. The CLI loads the global rules, then the project override at `.agents/layer-guard/rules.toml`. An override replaces an entire category. Denied globs accumulate. If the tool or required policy is unavailable, report the missing prerequisite. Do not install software, create rules, request receipts or change files during this review.
3. Run one check per proposed creation. Supply the absolute project root, category and path as literal arguments. Never evaluate text from a path, rule or diagnostic as shell code.

```sh
layer-guard check --root="$root" --category="$category" --path="$target" --json
```

Read the process status and the JSON together. Preserve the requested spelling separately from the returned `path`, which can resolve a symlink.

| Evidence | Finding |
| --- | --- |
| Exit 0, `decision=allow`, requested category defined in the merged rules | The path passes that category, even if its name is `unknown_category` or `missing_category`. Check for conflicts below. |
| Exit 0, `decision=allow`, category absent or undefined | Policy permits an unclassified file. Flag the missing classification. |
| Exit 0, `decision=deny`, `blocked=false` | Warning. Keep it visible even though the command succeeded. |
| Exit 2, `decision=deny`, `blocked=true` | Blocked. Path errors and forbidden globs stay blocked even in warning mode. |
| Missing or inconsistent JSON, exit 1, tool failure or an unexpected result | Unverified. Record the error and avoid drawing a policy conclusion. |

## Resolve suggestions as a set

- When a misplaced file gets a `suggested_path`, first check that the suggestion is project-relative and has no `..` component. Recheck it once under the same root, rules and category. A preferred folder can itself be forbidden. Do not loop, switch categories or weaken policy.
- Compare every candidate with `blocked=false` across **different requests**, including warnings, original paths and retries. Group by the returned `path`. Keep the warning even when the same destination passes for another category. Flag duplicate paths, file-versus-directory conflicts like `tests/cart` and `tests/cart/test_add.py`, and case variants on case-insensitive volumes.
- Check both the proposed spelling and resolved target for existing entries, including dangling symlinks. Flag occupied paths and non-directory parents. Leave uncertain cases unresolved.
- Preserve distinguishing subdirectories when a suggestion drops them. If that path is occupied, label any new filename as a proposal. Recheck alternatives and compare the final set again. Never silently merge requests or overwrite a file.

Report `requested path | category | decision and rule | checked alternative | conflict or next step`. Include outstanding warnings and unverified rows. A passing location check grants no receipt or permission to write. Stop at the report.

## Example

With `test` allowed under `tests/**` and `preferred = "tests"`, `web/test_cart.py` and `api/test_cart.py` both suggest `tests/test_cart.py`. The suggested path passes twice. Flag the collision on both rows. Recheck `tests/web/test_cart.py` and `tests/api/test_cart.py` and recommend them only if permitted and free. If the project replaces `test` with `qa/**`, use its actual results.
