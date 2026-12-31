# AGENTS.md – Repository Instructions

## Project

- Shared GitHub actions workflows.

## Commands

- `npm ci` - install dependencies.

## Architecture

- `actions/` - Shared steps

## Testing

- `npm run test` - run the Node and Python suites through `scripts/test.sh`.
  Local tests require `zip`, `unzip`, `lftp`, and OpenSSH's `sftp-server`.
  Set `SFTP_SERVER_BINARY` if the server is not at `/usr/lib/openssh/sftp-server`.
