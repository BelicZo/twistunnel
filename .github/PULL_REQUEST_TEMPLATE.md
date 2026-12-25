## Summary

<!-- Briefly describe what this pull request changes and why. -->

## Related issues

<!-- e.g. Closes #123, Relates to #456 -->

## Changes

-

## Testing

<!-- Describe the tests or manual checks you ran, and include relevant commands. -->

- [ ] `uv run --locked ruff check src tests packaging`
- [ ] `uv run --locked ruff format --check src tests packaging`
- [ ] `uv run --locked pytest -q`
- [ ] Added or updated tests for the behavior change
- [ ] Updated documentation (README / README.zh-CN / docs / CHANGELOG) where relevant
- [ ] Built and smoke-tested the standalone binary if packaging or dependencies changed

## Checklist

- [ ] The change is focused and backward compatibility impact is documented
- [ ] No real passwords, tokens, private keys, certificates, or internal hostnames are included
- [ ] Security-sensitive changes mention their threat model or risks in the description
