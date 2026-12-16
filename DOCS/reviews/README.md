# Gate 2 reviews: the steps that need people or accounts

These three steps close Gate 2, along with the live evaluations and the Sarvam set-up in the [README](../../README.md#gate-2-what-is-still-needed). Each step has a command or a document, and a way to tell when it is done.

| Step | Hand-off | Done when |
| --- | --- | --- |
| The platform's WhatsApp number | `reachloop whatsapp check` | It prints `READY` and exits with 0 |
| Native-speaker review | The workbook from `reachloop language-review export` | `reachloop language-review check` prints `DONE` for Hindi and Malayalam |
| Legal review | [Legal review brief](legal-review-brief.md) | Counsel has signed each point; the changes it asks for are made |

## The platform's WhatsApp number

1. In Meta Business Settings, add the platform's own number to the WhatsApp Business account, and register it on the Cloud API. Meta's +1 555 test number can send only to registered test recipients.
2. Create a system user and assign it the business account and the app. Generate its token with expiry "Never", and the `whatsapp_business_messaging` and `whatsapp_business_management` permissions.
3. Put the number's id, the business account id, the token, the app secret and the verify token in the server's settings ([WhatsApp guide](../guides/whatsapp.md#sending-and-routing)).
4. Submit the templates, and the Flows if you use them:
   ```powershell
   .venv\Scripts\python -m reachloop.cli whatsapp submit-templates
   .venv\Scripts\python -m reachloop.cli whatsapp publish-flows
   ```
5. Run `whatsapp check` until it prints `READY`. `WAIT` lines mean Meta is still reviewing. A `FAIL` line says what to do.

## Native-speaker review

The workbook holds every Hindi and Malayalam text the product speaks, matches or is tested on. It takes them from the code itself, so nothing is copied by hand:

- the Admissions template's opening lines;
- the incoming-call greeting, the goodbye, and the line spoken in place of an unapproved figure;
- the opt-out and greeting words in `domain/replies.py`;
- the language names and yes/no words read from uploads;
- the words the conversation tests use to spot "I am an AI" and "I am a person";
- the conversation scenarios, the analyser cases (code-mixed Hinglish and Manglish included) and the WhatsApp assistant cases;
- the voices in `agent/voices.yaml`.

1. Write the workbook, and the voice samples with a Sarvam key:
   ```powershell
   .venv\Scripts\python -m reachloop.cli language-review export --out review.xlsx --voices voice-samples
   ```
   The samples are each voice's openings, greeting, fallback line and goodbye. They are made at 8 kHz, the band a phone call carries. Without `--voices` the workbook is written with no samples.
2. Send the workbook and the samples to one Hindi and one Malayalam speaker. The "Read me" sheet tells them what to do. They mark each row OK, Change or Unsure, suggest wording, rate each voice, and sign.
3. Check the returned file:
   ```powershell
   .venv\Scripts\python -m reachloop.cli language-review check --file review-returned.xlsx
   ```
   It lists, with file and line:
   - the changes asked for and not yet made;
   - rows not judged yet;
   - text that changed after it was reviewed;
   - new text that is not in the pack.
4. Make the changes. A changed opening line is a new template version, and a changed prompt is a new prompt version. Run `check` again: a change counts as done once the code holds the reviewer's wording. Text that changed for any other reason goes back to the reviewer.
5. The step is done when `check` prints `DONE` for both languages and exits with 0. Keep the signed workbook with the release records.

A final listen on a real call still matters. The samples come from the voice engine directly, while a real call also passes through the phone network. Listen to the Gate 1 test calls in Hindi and Malayalam before the pilot.

## Legal review

Send counsel the [legal review brief](legal-review-brief.md). It covers three points:

- the AI disclosure wording;
- the calling-number series waiver;
- whether a WhatsApp "call me back" is consent to a call after the 7-day enquiry window.

For each, it gives what the product does, the exact wording, the questions, and what we change for each answer. Keep the signed brief with the release records, and update [Rule enforcement](../reference/rule-enforcement.md) with whatever changes.
