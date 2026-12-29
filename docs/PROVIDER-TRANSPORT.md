# NInfer transport reliability

The provider request retry is restricted to streamed, direct, non-pipeline local NInfer chat completions through HTTP port 8080 (host.docker.internal or loopback). Before the provider returns headers, a server disconnect, connection reset, or connection error gets at most two retries (250 ms and 1 s). The proxy can additionally mark its own pre-stream 502/503 failures with X-Tethys-Transport-Retryable: 1. Untagged HTTP failures, timeouts, user cancellations, external providers, and streams whose response headers have already arrived are not replayed. A replay sends only the same serialized inference payload, not the previously executed tools. This does not claim that a partially delivered generation can be safely replayed.

Saved streamed replies preserve the last provider finish reason in the message and record generation_termination and last_provider_finish_reason in message metadata. Completed, incomplete, tool-only, cancellation, error, and unknown outcomes are distinguished without treating an absent provider reason as EOS. The metadata is diagnostic; existing UI completion lifecycle and tool approval semantics remain unchanged.

The production hotfix can be validated without writes using:

```sh
docker exec -i -u 0 open-webui python - /app --check < patch_provider_transport.py
````

Once active chats finish, apply the same script without --check and restart open-webui. A backup path is printed. The full preview builder also applies this overlay after the other patches. The power proxy source and transport updater are maintained in kotaru34/nvdriver, branch tethys/prefill-stall-recovery.

