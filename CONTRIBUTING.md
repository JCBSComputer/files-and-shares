# Contributing

Thank you for helping improve Files & Shares. Discuss large changes in an issue
before starting work. Submit changes through a pull request for maintainer review.

## Submitting a change

1. Fork the repository and create a branch for your change.
2. Keep the change focused. Explain the problem, the approach, and how you
   verified it in the pull request.
3. Run the Python tests and check the applet from the project root.

   ```sh
   /usr/bin/python3 -B -m unittest discover -s tests -v
   cargo check --manifest-path cosmic-applet/Cargo.toml --locked --all-targets
   cargo check --manifest-path cosmic-applet/Cargo.toml --locked --all-targets --all-features
   ```

4. Add tests for changed behavior. Include the steps used to test the COSMIC
   applet or Samba behavior when those areas change.
5. Wait for maintainer review. Address requested changes and explain any
   limitations. Further code changes require another review.

## Safety rules

- Never commit passwords, tokens, private keys, personal information, or
  device-specific paths and addresses. Use example values in tests.
- Explain changes to privileged commands, file permissions, network access,
  dependencies, installers, and bundled binaries. Include their source and
  how they were built.
- Do not add hidden behavior, unexplained downloads, telemetry, or code that
  runs during installation without a clear purpose and review.
- Do not attach private files or unredacted logs. Report vulnerabilities as
  described in [SECURITY.md](SECURITY.md).
- Keep discussion respectful. Follow [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

Passing tests helps the review and cannot establish that a contribution is safe.
Maintainers review the diff and decide whether to merge it.

For public repositories, maintainers should require approval for all external
contributors' workflow runs in GitHub Actions settings. Review the changes,
including workflows, build scripts, and dependencies, before approving a run.
