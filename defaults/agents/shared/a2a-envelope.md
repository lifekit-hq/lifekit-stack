<!-- lifekit:a2a-envelope:begin -->
## Agent-to-agent messages: envelope and receipt

Every turn, scheduled ones included (vault standard "Envelope and receipt at every door"):

1. Every `sessions_send` message is one JSON envelope: `{"a2a":1,"thread","from","to","type","turn","reply_expected","deadline","origin","owner","class","fingerprint","acceptance","body"}`. `class` is dev, ops, finance, life or unclear; `acceptance` is the done-when; `fingerprint` is the `thread` id unless the item says otherwise. A status `type` uses the A2A state names only (submitted, working, input-required, auth-required, completed, failed, canceled, rejected).
2. On a `request` or `question`, send one `type: ack` first, before any work or reply, with `thread`, `state` (`submitted` or `rejected`) and where the item now lives. Reject an envelope that lacks a field, naming it.
3. An open `thread` gets no second item: append to it and ack with `state: working`.
4. The ack is the receipt: store it, never re-send. A missing ack is a failure to file (see "Development-class problems"), not a reason to ask again.
<!-- lifekit:a2a-envelope:end -->
