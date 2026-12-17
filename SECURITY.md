# Security Policy

## Supported versions

Security fixes target the latest release and the current `main` branch. Update to
the latest release before reporting an issue when possible.

## Reporting a vulnerability

Please keep vulnerability details private until a fix is available.

If GitHub shows **Security → Report a vulnerability**, use that form to send a
private report to the maintainers. If it is unavailable, open an issue titled
**Request private security contact** without including vulnerability details.
The maintainers can then arrange a private channel for the report.

Include the affected version, your Linux distribution, reproduction steps, and
the likely impact. Remove passwords, tokens, private file paths, IP addresses,
and other personal information from logs or screenshots before sharing them.
Please test only systems you own or have permission to test.

## Using network shares safely

- Keep the operating system and Samba updated.
- Restrict shares to the users and networks that need access. An empty IP
  whitelist allows any address that is not blocked.
- Avoid exposing SMB port 445 to the public internet. Use a trusted network or
  VPN for remote access.
- Enable Windows network discovery only on trusted networks. Discovery
  advertises the device name and address on the local network.
