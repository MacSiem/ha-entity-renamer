# Entity Renamer

![Entity Renamer — preview and apply device and entity renames in bulk](banner.png)


<!-- marketing-gallery -->
<p align="center">
  <a href="docs/screenshots/marketing/showcase-01.jpg"><img src="docs/screenshots/marketing/showcase-01-800.jpg" alt="Readable entity IDs" width="400"></a>
  <a href="docs/screenshots/marketing/showcase-02.jpg"><img src="docs/screenshots/marketing/showcase-02-800.jpg" alt="Know what a rename touches" width="400"></a><br>
  <a href="docs/screenshots/marketing/showcase-03.jpg"><img src="docs/screenshots/marketing/showcase-03-800.jpg" alt="Rename by device" width="400"></a>
  <a href="docs/screenshots/marketing/showcase-04.jpg"><img src="docs/screenshots/marketing/showcase-04-800.jpg" alt="A log of every change" width="400"></a>
</p>
<!-- /marketing-gallery -->

Bulk-rename Home Assistant devices and entities — `entity_id`, friendly names,
or a whole device's entities at once by prefix — with an impact preview for
references visible through Home Assistant's APIs.

> **Unreleased 5.0.0 candidate:** This branch describes development after public
> 4.6.1. The candidate packages its backend and full card as one integration.
> The root JavaScript remains a compatibility card for existing Dashboard
> installations; it does not install or activate the integration. Installation
> and migration instructions describe a candidate, not a release announcement. The
> confirmed HACS entry switch applies to the separate HACS installation; it does
> not automatically uninstall the existing card.

[![Version](https://img.shields.io/github/v/release/MacSiem/ha-entity-renamer)](https://github.com/MacSiem/ha-entity-renamer/releases) [![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

## Public release 4.6.1

The published 4.6.1 dashboard plugin browses the registries, queues entity and
device renames and writes confirmed changes through Home Assistant's registry
APIs. Its dependency options are disabled and marked **Coming soon**; it does
not automatically rewrite YAML or dashboard references and does not include a
companion integration. Review and update affected references separately.
The installation steps below are for this public release.

## Candidate version boundaries

The HACS minimum of 2025.6.0 is a coarse installation filter, not a claim
that all later Home Assistant versions support the migration backend. Native
write paths have version and family-specific checks; availability depends on
the exact operation and its dependencies. In particular, a read-only result on
2025.6 is not evidence of migration support. Intermediate versions and beta builds are not covered unless identified below.
Some read-only functions may remain available; unverified paths refuse or
report incomplete data rather than granting migration authority. See the
[candidate migration guide](MIGRATION.md).

### Tested versions and scope

The tests used controlled Home Assistant installations. Each result applies to
the listed Home Assistant version and dependency configuration.

| Versions | Tested scope and limits |
|---|---|
| Core 2026.11.1 | A reviewed rename and a separately reviewed inverse preserved the source and consumer history. A dependent automation stayed quiet during the changes and reacted once to a new source reading in each direction. A change to the selected device after review caused Apply to refuse the operation. A separate mixed test with HomeKit, Utility Meter and Powercalc 1.27.0 preserved earlier and newly recorded history through a reviewed rename and a fresh inverse. |
| Core 2026.12.0 to 2026.12.3 | The native tests that qualify 2026.11.1 ran on 2026.12.0 and 2026.12.3, including a reviewed rename of a device entity that no YAML configuration uses and its inverse. Every Core file the native checks rely on was reviewed against 2026.11.1 (2026.12.0) and 2026.12.0 (2026.12.3). In 2026.12.1 and 2026.12.2 these files are identical to 2026.12.0; targeted native tests ran on 2026.12.2. Changes that involve Powercalc entities are refused on 2026.12: Powercalc 1.27.0 does not load on Core 2026.12, and Powercalc 1.27.1 has not been qualified with this profile. Unrelated renames with Powercalc installed were last tested on 2026.12.0b3 with Powercalc 1.27.1. |
| Core 2025.6.0, 2026.10.2 and 2026.10.4 (candidate 5.0.0) | On a fresh installation, a reviewed rename of a device entity and the separately reviewed inverse completed, with the registry read back after each step. |
| Core 2026.11.3 | Uses the 2026.11.1 profile. Of the Core files the native checks rely on, only one log message differs from 2026.11.1. Targeted native tests ran on 2026.11.3. |
| Other releases newer than 2025.6.0 (not tested) | Use the closest older profile. Home Assistant shows a Repairs warning that this version was not tested and behaviour is unconfirmed; the card and the confirmation before Apply show the same notice. Renaming an entity that no YAML configuration uses is refused on such a release. |
| Core 2024.7.0 and 2025.1.4 (below the minimum) | The card loads and shows current names. Every rename is refused before any change, and Repairs reports the version as unsupported. |
| Core 2026.12.0b3 | An ordinary reviewed rename and inverse preserved source and consumer history. A separate test with Powercalc 1.27.1 preserved history and ongoing Powercalc readings for an unrelated rename and inverse. Review refused changes to the Powercalc entity and its source when their dependencies could not be verified. |
| Core 2026.11.1 (MQTT, REST and Command Line built-ins) | Targeted native tests cover qualified independent coexistence and refusal of related, dynamic or changed configuration. They do not establish migration of these integrations’ entities or full end-to-end coverage. |
| Core 2026.10.4 | Targeted admission without these three integrations was tested; their coexistence was not tested on this version. |
| Core 2026.10.4 and 2026.11.1 | Targeted Energy cost continuity checks included transiently unavailable metadata. These checks do not establish the full mixed-flow result on 2026.10.4. |
| Core 2026.11.0 | Historical scoped native testing and source equivalence are available; no exact latest-candidate pass is claimed. |
| Core 2025.6.0 | Read-only behavior and refusal of an active card were checked. Dependency migration on this version was not tested or established. |
| Powercalc 1.26.1 | No passing test is claimed for this exact version. It is unsupported on Core 2025.6. |
| HACS 2.0.5; Renamer 4.6.1, transition 4.6.2 and candidate 5.0.0 | An earlier candidate was installed and migrated through a controlled HACS feed. |
| button-card 7.0.1; Bubble Card version unknown | Historical rendering included the actual button-card file and a card UI test. The Bubble Card version was not established; no general custom-card compatibility is claimed. |

## How the unreleased candidate works

1. **Devices and entities from the registries.** On load, the card fetches
   every device (`config/device_registry/list`) and entity
   (`config/entity_registry/list`), groups entities under their parent
   device, and lets you search across both.
2. **Queue renames without touching anything yet.** Expand a device to add an
   entity to the queue with a new `entity_id` and/or a new friendly name
   using the inline form (**Add to queue** or **Cancel**, Enter or Escape),
   rename the device's display name, or use **Change prefix** to bulk-rename
   every entity under a device that shares a common `object_id` prefix (e.g.
   `sensor.old_*` → `sensor.new_*`).
   The **Automatic IDs** tab calls the same Home Assistant command as
   **Recreate entity IDs**, shows proposed changes grouped by device, and
   lets you queue one entity, one device or all eligible rows. HA chooses the
   names using its current language and entity ID format. Rows with no
   automatic ID or a target collision are shown but cannot be queued.
   Devices are sorted by their displayed name. Queuing keeps this tab and
   expanded device groups open; queued entries are marked **In Queue**.
   Remove a proposal in **Queue** to make it available for queuing again.
3. **Analyze impact before applying.** The Queue tab's **Analyze Impact**
   button calls `search/related` for each queued entity to list the
   automations, scripts, and scenes that reference it, then scans every
   Lovelace dashboard (`lovelace/dashboards/list` + `lovelace/config`) for raw
   references where those resources are readable. You may still need to check
   YAML, templates and other references manually.
4. **Review the server plan.** In this candidate, **Apply Changes** opens a
   confirmation from which **Prepare review** creates a server-owned review of
   the selected registry changes and recognized dependencies. Review every listed change, coverage limitation
   and conflict. Preparing and previewing do not apply the plan.
5. **Decide before writing.** Before applying, the card recommends a full
   Home Assistant backup and warns that a required reload may interrupt running
   automations and scripts. Cancel or Escape keeps the queue and sends no apply.
   Continue submits the reviewed operation once. A changed account, role,
   connection or expired review requires a new review; an old confirmation is
   not reused. Do not assume a change of authority can interrupt a native effect
   already in progress: check the outcome rather than repeating it.
6. **Wait and check the outcome.** Apply, inspection and restore can take
   several minutes depending on the instance and data; no duration is
   guaranteed. The journal reports observed steps, not a percentage or proof
   of completion. Check the separate inspection and registry results. If an
   outcome is unknown, do not repeat the write. Use **Find previous operations**
   and **Check status and inspect**; restore is offered only after a fresh
   inspection admits the exact scope and you separately review and confirm it.
   If a dependency needs manual attention, the card explains the reason and the
   next step. The result summary repeats that guidance for refused attempts.
   For a completed operation involving HomeKit, Utility Meter and Powercalc,
   reversing the rename uses a new Review and Apply with the old and new names
   swapped; it is a separate operation. Check its dependencies and result.
   An uncertain state may require recovery from your full backup.

## Scope and limitations of the candidate

The reviewed flow covers selected entity/device registry changes and recognized
references, including qualified Template, Automation, Script, dashboard,
helper, integration and Powercalc/Energy cases. Coverage is determined for the
particular plan, not for an entire integration family. On Core 2026.11.1,
qualified independent MQTT, REST and Command Line configurations can coexist
with a selected plan; unknown shapes and references to selected IDs are refused.
This does not migrate those integrations’ entities. Unsupported or dynamic
cases that cannot be safely admitted are refused; the review also identifies
scan limitations. Custom or external consumers may not be discoverable, so
check them separately. Tests cover multiple Home Assistant versions and
instances with different data; they cannot guarantee every configuration.

Renaming a UI Template sensor helper’s own ID can be refused, including for
constant and source-referencing helpers, even on Core 2025.6.0 or 2026.10.4.

Some plans are qualified only on older Core releases (2025.6.0 and 2026.10.x,
for Integration helpers also 2026.11.0). On Core 2026.11.1, 2026.11.3 and
2026.12.x, Review refuses them before any change:

- changing a script's own ID (the script key), including Powercalc group and
  Integration helper own IDs;
- renaming a UI Template helper, or renaming an entity referenced by a UI
  Template helper when the plan must update that helper, including plans with
  YAML templates, automations or scripts;
- an Integration (Riemann sum) helper whose source entity is renamed;
- on Core 2026.12.x, any plan that involves Powercalc entities.

On Core 2026.10.4, when a plan requires controlled Automation reload,
a pending `for:` timer in an enabled automation can make review refuse even
if that automation does not reference the renamed entities. Wait for the timer
to finish, then prepare a new review. The refused review does not reload the
automation or cancel the pending timer in the tested case.

For an admitted plan the candidate checks the affected Recorder history and statistics,
identity and values. Historical coverage is limited to the tested scopes; verify
the result for your own data. This is not a
claim that every possible setup or interrupted operation can be restored.
On Core 2026.12.0b3 with Powercalc 1.27.1, a fixed-power sensor configured
through the UI followed a different source after that source reused the old
entity ID, even after a Powercalc reload. Its earlier readings remained visible.
Renamer stops an affected plan before applying it. Keep the current IDs and
check the source of each affected sensor in Settings → Devices & services → Powercalc.

For Powercalc 1.26.1, Home Assistant 2025.6 is unsupported; Powercalc itself
requires 2026.4 or newer. Other candidate components have their own supported
version checks. With native precision 2, ordinary Powercalc reload may round
its displayed/restored value; do not assume lossless precision beyond native
behavior. Keep the full backup and verify the actual result.

| Automatic | Your review |
|---|---|
| Load registries and prepare proposals | Choose changes and inspect the plan and coverage limits |
| Check recognized dependencies and validate the reviewed operation | Check undiscovered external, custom, dynamic and unsupported references; update them manually where needed |
| Show observed progress and independent inspection | Decide whether an admitted restore should be performed |

## Screenshots

The following images show the **unreleased 5.0.0 candidate** running in a
synthetic Home Assistant instance. The backup warning appears after a server
review and before an admitted write; the test instance contains only synthetic
data. These images are not from the public 4.6.1 plugin.

| Installed card | Backup warning — English | Backup warning — Polish |
|---|---|---|
| ![Candidate Entity Renamer card in a synthetic Home Assistant instance](docs/screenshots/candidate-card-light.png) | ![Candidate backup and reload warning in English](docs/screenshots/candidate-backup-en.png) | ![Candidate backup and reload warning in Polish](docs/screenshots/candidate-backup-pl.png) |

The historical 4.5.0 queue images below show the earlier public frontend; they
do not show the candidate's server review or recovery screens.

| Light | Dark |
|---|---|
| ![Historical rename queue, light theme](docs/screenshots/card-queue-light.jpg) | ![Historical rename queue, dark theme](docs/screenshots/card-queue-dark.jpg) |

*Three synthetic area-prefix proposals in the queue before confirmation or any
registry write. Dark mode follows your Home Assistant theme.*

## Installation of public 4.6.1

The following instructions describe the released frontend. For the unreleased
one-package 5.0.0 candidate, including fresh installation and the planned
4.6.1 → 4.6.2 bridge → 5.0.0 migration path, see the
[draft migration guide](MIGRATION.md). The 5.0.0 release is not yet published.

**Prepare HACS** in the migration guide applies to the separate HACS 2.0.5
installation. Home Assistant's built-in Marketplace can automatically take over
an older HACS installation. On Core 2026.12.0b3, the 4.6.2 bridge was tested
through an update and rollback. If you use the built-in Marketplace, stay on
the bridge until the Integration category is publicly available and its
migration instructions have been verified.

Requires **Home Assistant 2025.6 or newer** for the automatic ID preview.

1. Open HACS and search for **Entity Renamer** in the **Dashboard** category.
2. Download the latest release and reload your browser.
3. Open your dashboard, choose **Edit dashboard → Add card → By card**, and search for **Entity Renamer**.
4. Select the card, review its live preview and choose **Save**. No YAML or entity selection is required.

If the repository is unavailable in your HACS catalogue, add
`https://github.com/MacSiem/ha-entity-renamer` as a custom repository in
category **Dashboard** (Lovelace plugin).

## Quick start

The card picker opens the visual editor with working defaults. Optional YAML configuration:

```yaml
type: custom:ha-entity-renamer
```

That's it — no options are required. The visual editor also offers a title, tab selection and help/support preferences.

## Card options

All options below are available in the visual editor. Additional YAML fields are retained when editing.

| Option | Default | Behavior |
| --- | --- | --- |
| `title` | Localized tool title | Custom heading; empty uses the default. |
| `default_tab` | `devices` | Initial view: `devices`, `automatic`, `queue` or `log`. Must be included in `tabs`. |
| `tabs` | All four | Visible views in the standard order. An empty/invalid list falls back to all views. Internal queue/history flows can reveal their required view. |
| `show_help` | `true` | Collapsible instructions. Starts collapsed below 500 px; closing is remembered for the current HA account in this browser. |
| `show_support` | `true` | Optional administrator support link; existing dismissal is respected. |

```yaml
type: custom:ha-entity-renamer
default_tab: devices
tabs: [devices, automatic, queue, log]
show_help: true
show_support: false
```

Selecting **Queue area prefixes** in a device's details adds proposals such as `sensor.salon_temperature` for review. An entity's area takes precedence over its device's area. Unknown areas and names that cannot form a valid prefix produce no proposal; an existing prefix is not repeated. Existing queued proposals are retained. Area names are converted to lowercase ASCII identifier segments. This action only reads the area registry and prepares drafts; it does not rename entities.

## Features

- **Device & entity browser** — search across devices and entities, grouped
  by device.
- **Entity rename** — change `entity_id` (object_id), friendly name, or both,
  per entity.
- **Device rename** — rename a device's display name.
- **Bulk prefix rename** — rename every entity under a device that shares a
  common `object_id` prefix in one action.
- **Recreate entity IDs preview** — compare with HA's own automatic ID
  calculation, queue per entity/device/all, and reject stale or colliding IDs.
- **Impact analysis** — inspect references that HA's related search and
  readable dashboards expose before you rename.
- **Rename history** — recorded attempts and independently verified outcomes, kept
  in this browser for the originating administrator. An ACK alone stays unconfirmed.
- **Export completed history** — JSON, CSV or TXT with the exact file preview and
  a filename before download. The default uses paired pseudonyms; explicitly opt in
  to strict old/new entity IDs for your private mapping. Names, raw errors, accounts,
  addresses, tokens and configuration are excluded. Recorded reference counts keep
  missing data distinct from zero and disclose partial dashboard coverage.

## FAQ

**Does this rename entities immediately when I add them to the queue?**
No. Adding an entity or device to the queue only stages a proposal in the card.
Preparing a review can store preparation data on Home Assistant; it does not
apply the selected rename.

**Will this update my automations and dashboards automatically?**
The unreleased candidate can update admitted references in the reviewed plan.
It does not claim to discover or update every external or custom reference.
The public 4.6.1 release does not automatically migrate dependencies.

**Do I need to restart Home Assistant after a rename?**
A plan may require an integration reload. A reload can interrupt running
automations or scripts; inspect the plan and check the affected behavior afterward.
When the plan needs this reload, Review first checks every enabled automation in
the instance, not only the ones that use the renamed entities. On Core 2025.6 and
2026.10 the check covers only state triggers without `for:` and event triggers,
and automations without conditions. If any enabled automation uses another
shape (for example a state trigger with `for:`, a time or template trigger, or a
condition), Review refuses the plan and nothing is written. Depending on the
configuration, it reports that the selection or automation state could not be
safely verified. A pending `for:` timer of such an automation
keeps running and fires as usual.
A routine Core restart is not implied by every rename.

**Does this send data anywhere?**
The card communicates with your Home Assistant instance, and the candidate
backend reads registries, configuration and relevant Recorder data to prepare and inspect
a plan. An administrator-confirmed admitted operation can write the reviewed local
changes and a local journal; browser history and preferences remain in that browser. The
card does not automatically submit an issue report; the GitHub issue and
optional support links open external sites only when selected. Review exports
before sharing them, and never include private configuration or credentials
in a public issue.

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

## Support

- [Buy Me a Coffee](https://buymeacoffee.com/macsiem)
- [PayPal](https://www.paypal.com/donate/?hosted_button_id=Y967H4PLRBN8W)

The optional in-card support link is shown only to administrators. Dismiss it in the card or set `show_support: false` in the card configuration.

## License

MIT, see [LICENSE](LICENSE).

## Privacy and data

The card reads entity and device registries and available references. The
candidate backend also reads relevant local configuration, registry, dependency,
state and history data to prepare and verify a plan; an admitted operation can
write affected registries and configuration. It keeps server-side preparations,
operation journals and receipts in Home Assistant storage for verification and
recovery. Those records and normal Home Assistant logs can contain identifiers,
paths or other sensitive information: protect your backups, logs and HA storage.
The backend can also keep local YAML before-images under
`.storage/ha_entity_renamer_backups` for its transaction, which are not a full
Home Assistant backup. It also stages file changes under
`.storage/ha_entity_renamer_pending`. Validation stages copies outside the HA configuration
directory in a private temporary directory; these copies can contain secrets.
Normal cleanup removes the temporary directory, but an interruption or crash
may leave it behind. Protect and check the host's temporary storage as well.
The server review is time-limited; an uncertain outcome must not be retried.

Rename history and help/support preferences are stored in this browser for the
Home Assistant origin. New history is scoped to the administrator account;
changing authority removes the prior account's results from the current card,
but does not imply that all stored data has been deleted. Older unscoped history
can be reviewed explicitly, with its account origin unknown. History is not
synchronized between browser profiles. Queued proposals are held in memory.

Completed history can be exported as JSON, CSV or TXT. The default uses paired
pseudonyms; an explicit option includes old/new entity IDs. Preview the file and
keep exports private. Where supported, Save As is confirmed only after a
readback of identical bytes; a browser download initiation alone does not prove
that a file was saved. The warning dialog does not create or verify a full
Home Assistant backup or submit an issue report.

See [SECURITY.md](SECURITY.md) for safe vulnerability reporting and [NOTICE](NOTICE) for licensing notices.

### Finding proposals in large registries

Devices and Automatic IDs share natural name sorting in the Home Assistant language. Use the search and counted filters **All**, **To queue**, **In queue**, **Conflicts** and **New**. Conflicts refer to the current Automatic IDs comparison; run the comparison to discover them. Changing a filter does not change the queue. **Queue visible (N)** and per-device actions add only the visible matching eligible proposals.

Adding or removing proposals keeps the list position, expanded groups and keyboard focus. Queued status is text beside a single **Remove** action. Devices and Automatic IDs share the same headers and entity counts.

**New** means created in the Home Assistant registry within the last seven days; migrated entries with an unknown creation time are not marked. Choose **Newest** or **Name A–Z / Z–A** and expand or collapse groups.

The queue groups proposals by device and shows their source: Automatic IDs, Manual, Prefix or Area. Removing one proposal offers **Undo** for eight seconds and restores the same proposal at its original position. **Clear** replaces any individual undo with an eight-second undo for the cleared batch, including device-name drafts; newer proposals take precedence when restoring. Opening confirmation, disconnecting or changing accounts cancels undo. The queue bar also includes queued device-name changes. Applying changes retains the existing administrator permission, impact review and explicit confirmation.

#### Automatic IDs preview

The screenshots below show a synthetic Home Assistant fixture. The comparison shows three entities on one QA device, with one queued proposal and no registry writes. Queued entities show a text status and one Remove action.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/card-automatic-dark.jpg">
  <img src="docs/screenshots/card-automatic-light.jpg" alt="Automatic IDs with counted filters, naturally sorted devices, queued markers and the queue bar" width="644">
</picture>

History dates use the browser/system time zone by default and respect explicit Home Assistant profile choices for local/server time, date language and 12/24-hour format. Open history refreshes when those preferences change. Full ISO timestamps and the displayed time zone remain under **Time details**; legacy entries that only stored a time are explicitly marked **date unknown**. **Source and limits** retains the complete explanation and can be opened with the keyboard.
