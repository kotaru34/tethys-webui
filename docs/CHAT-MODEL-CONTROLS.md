# Chat-local model controls

Applies to all native saved chats, for administrators and ordinary users.
The existing model editor → Model Controls → Default for new chats selector
chooses the default independently for each generic control. The options,
labels, order, inference parameters and developer hints are still defined by
the model; there are no fixed thinking or task-mode keys.

- New chat or legacy chat without a saved choice: resolve the currently
  configured model default. Do not copy user-global settings.
- Explicit choices persist in `chat.params.model_controls[modelId][controlId]`
  via the existing owner-authorized parameters PATCH. The server persists
  the first request before inference for chats created by the completion route.
- Default clears the explicit choice. Deleted controls/options fall back to
  the current catalog; renamed labels with stable IDs retain their choice.
- Switching chats or refreshing the browser restores the saved selection.
  Temporary/unsaved chat selections are local until an actual chat is saved.
  Explicit clones/forks inherit the copied chat parameters.
- Existing user-global model-control settings are ignored by native chat UI.
  They are not deleted or retroactively assigned to old chats (their chat
  of origin cannot be determined).
- Existing provider validation, community access rules, retry reasoning,
  and immutable guidance journal remain unchanged. No schema migration.
- Concurrent browser/device writes to the same chat use the existing
  chat-params last-write-wins semantics. Different chats are independent.

The CI build and Chromium checks must pass before applying the live overlay.
The installer uses the existing checked frontend artifact and rollback
transaction; it will refuse missing previous overlays or mismatched revisions.
The durable source build includes the same change.
