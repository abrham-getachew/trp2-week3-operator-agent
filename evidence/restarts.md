# Restarts and exactly once

The submitted week has one crash (`results/submitted/summary.json`, `restarts`): simulated crash after send_mail mail:p-nimbus-kwame:re:m-in-p-nimbus-kwame-2 was accepted, before it was recorded.

* restart step `00436`: open effects ['mail:p-nimbus-kwame:re:m-in-p-nimbus-kwame-2'], events in flight ['mail-m-in-p-nimbus-kwame-2'];
* the open effect's key `mail:p-nimbus-kwame:re:m-in-p-nimbus-kwame-2` is in the sandbox outbox **1 time(s)**;
* every key in the outbox is unique: **90 keys for 90 messages**.

## A real process killed and restarted

`tests/test_process_restart.py` kills the agent's process with `os._exit` (no cleanup) right after the mail service accepted a message, before the agent recorded the answer; a new process resumes from the files on disk. Two cases: a message sent on the owner's approval, and a follow-up sent alone. In both the message exists once, the open effect is finished with the same key, nothing is left `processing`, and the agent's record of messages matches the service. Case 1 failed on 1.5.4 (the approved action stayed open) and passes on 1.5.5 (FAILURES.md, last section).
