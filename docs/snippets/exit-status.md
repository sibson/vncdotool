| Code | Name | Meaning |
| ---- | ---- | ------- |
| 0    | `SUCCESS` | all actions completed |
| 1    | `ERROR` | unexpected error |
| 2    | `USAGE` | bad command line or unknown action |
| 3    | `AUTHENTICATION_FAILED` | authentication failed, usually a wrong password |
| 10   | `CONNECTION_FAILED` | could not connect: refused, unreachable, or name lookup failed |
| 11   | `CONNECTION_LOST` | connection closed before the actions finished |
| 20   | `PROTOCOL_ERROR` | server spoke something vncdo could not understand |
| 30   | `COMMAND_FAILED` | an action failed, such as writing a capture to an unwritable path |
| 40   | `TIMEOUT` | connecting, or one `expect`, `stable`, `capture` or `resize`, waited longer than `--timeout` |
