# Security

LoopBuster is a detection library. It does not execute agent tools and it does not phone home.

## Reporting

Report vulnerabilities through the GitHub security advisories page for this repository, or by opening a private issue if advisories are unavailable. Please include a minimal reproduction and the version you ran.

## Notes for operators

- The dashboard API has no authentication. `start_dashboard()` binds to `127.0.0.1` by default. Do not pass `host="0.0.0.0"` on an untrusted network.
- History entries and dashboard logs can contain tool arguments. Treat them as sensitive.
- Redis payloads are JSON, size-limited, and malformed values are dropped. Do not point the backend at a Redis instance shared with untrusted writers if those keys use the `loopbuster:` prefix.
- The MCP server speaks JSON-RPC on stdio. Tool errors are logged locally and are not returned with stack traces.
- Optional embedding backends download model weights from the model host you configure. The default scorer does not.
