# Review a file plan with Layer Guard

You have two new tests, `web/test_cart.py` and `api/test_cart.py`. Your policy suggests `tests/test_cart.py` for both. Each suggestion passes on its own. Together they would overwrite one another.

The [review-file-plan skill](skills/review-file-plan/SKILL.md) asks the agent to run the local policy check, retry suggestions and compare the resulting paths across the plan. It also reports warnings that return exit code 0. The plugin contains instructions only. It registers no hooks or servers and grants no write permission.

## Use it in a project

Use a trusted Layer Guard 0.3.0 installation with Python 3.13 or later and existing [placement rules](https://github.com/ztxtech/layer-guard/blob/83ad0afb46a44e2c7f1d00ddf193d19b690ac1b8/README.md#2-准备全局规则). From your project, run `copilot --plugin-dir /absolute/path/to/layer-guard/.github/plugins/layer-guard` with the path to a reviewed checkout. Then ask the agent to review a plan.

> Use review-file-plan to check two new tests, web/test_cart.py and api/test_cart.py. Show me any colliding suggestions and recheck distinct alternatives. Don't change files.

The result depends on your rules and existing files. Under `tests/**`, two possible alternatives are `tests/web/test_cart.py` and `tests/api/test_cart.py`. A project override may change both destinations.

## Reproduce the collision without an agent

With uv and Git available, run this in Bash or Zsh on macOS or Linux. It uses a pinned Layer Guard commit, an empty directory and temporary rules. uv may download and cache the tool, Python and build dependencies. Your project and global rules stay untouched.

```bash
(
  demo=$(mktemp -d) || exit 1
  trap 'rmdir -- "$demo"' EXIT
  rules='version = 1
categories.test = { allowed = ["tests/**"], preferred = "tests" }'
  commit=83ad0afb46a44e2c7f1d00ddf193d19b690ac1b8
  for target in web/test_cart.py api/test_cart.py tests/test_cart.py \
                tests/web/test_cart.py tests/api/test_cart.py; do
    status_code=0
    result=$(uvx --isolated --python 3.13 \
      --from "git+https://github.com/ztxtech/layer-guard@$commit" \
      layer-guard check --root "$demo" --rules /dev/stdin \
      --category test --path "$target" --json <<< "$rules") || status_code=$?
    printf '%s\n' "$result"
    case "$target" in
      web/*|api/*)
        [[ $status_code == 2 && $result == *'"decision": "deny"'* &&
           $result == *'"suggested_path": "tests/test_cart.py"'* ]] || exit 1 ;;
      *) [[ $status_code == 0 && $result == *'"decision": "allow"'* ]] || exit 1 ;;
    esac
  done
)
```

The first two results suggest the same path. The remaining three pass. The CLI checks one path at a time. The cross-file comparison happens when the agent follows the skill.
