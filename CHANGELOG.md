# Changelog

## Unreleased

### Upgrading

- **NetBox 4.8 is supported, with netbox-branching 1.3.** NetBox 4.7.6 and later stay supported, with netbox-branching 1.2.2 or 1.3.
- **netbox-branching 1.3 shows a branch only to users who hold `view_branch` on it.** Grant it to every requester and reviewer before you upgrade, as [Installation](https://antoinekh.github.io/netbox-change-control/installation/#upgrading-to-netbox-48) explains.

### Changed

- **The review form moves to the Changes tab**, below the changes that it covers. The change request page and its Reviews tab link to it. On these pages, a review could cover a change made after the reviewer read the Changes tab.
- Internal: CI runs the unit tests on NetBox 4.7.6 with netbox-branching 1.2 and 1.3, and on NetBox 4.8.0-beta1 with 1.3; the browser tests run on both NetBox versions. The development stack runs NetBox 4.8.0-beta1, in a compose project of its own.
- Internal: CI lints with ruff 0.17.6 through `make lint`, which also checks `dev/ci/`.
- Internal: ruff checks more rules: Django, timezone-aware datetimes, logging and comprehensions.
- Internal: the automatic merge job inherits the job defaults of NetBox, as NetBox 4.8 requires.
- The summaries of the **No conflicts with main** and **Comment threads resolved** checks give a number of objects or threads, without object names.

### Fixed

- **NetBox no longer logs a "No pre-change snapshot" warning each time the plugin changes a change request, review, thread or check.**
- **The changes of a branch show only to a user who holds `view_changediff` and may view that branch**, as in netbox-branching 1.3: on the Changes tab, in the conflict list and in the comments, also through the REST API and the search. A reviewer who may not view them is told so in place of the link to the review form. The Changes tab opened by its address needed only view on the change request.
- **A comment can no longer be moved** to another change request, change or thread through the REST API. A move could reach a completed or abandoned change request, which takes no new comment.
- **The `return-to-draft` REST action needs only `change_changerequest`**, as documented. It also required `add_changerequest`.
- **The reviews of a completed or abandoned change request can no longer be added, edited or deleted.** The REST API and the review form accepted them, also when the request finished while the review was saved.
- **A stale approval no longer counts again while the branch syncs or waits for its migrations.** The request could return to Approved and announce it.
- **A review no longer covers a change that the reviewer did not see.** It is refused if the branch or the change window changed after the Changes tab was opened. On the edit form of a review, a new decision is refused if they changed since the review.
- **The approval of an empty branch no longer covers its first edit**, when that edit was not committed yet.
- **A change request is not ready to merge while its branch is not ready**, for example during a sync or before its migrations. The page, the list and `ready_to_merge` said that it was.
- **An automatic merge waits for a branch that is not ready.** It started, failed, and then stayed stopped.
- **The approval of a deactivated user no longer counts** on an open change request, which returns to Needs review.
- **A refused review keeps its decision and comment in the form.** The reviewer had to type them again.
- **Two simultaneous edits no longer fail when they attach the same policy or check.** One of them ended with a server error.

### Documentation

- The REST API page shows how to list change requests faster with `omit` and `fields`: 10 queries instead of 560 for 50 requests.

## 0.9.0 - 2026-11-25

### Upgrading

- **NetBox 4.7.6 or later is required.** Its event rule forms list the event types of every plugin ([netbox#23652](https://github.com/netbox-community/netbox/issues/23652), fixed by [netbox#23688](https://github.com/netbox-community/netbox/pull/23688)), so the workaround of 0.6.1 is removed. Stay on 0.8.x on NetBox 4.7.0 to 4.7.5.
- **Migrate every open branch.** This release adds migrations, so netbox-branching marks existing branches **Pending migrations** until you run **Migrate** on each one.

### Changed

- **Deleting a branch abandons its open change request.** A migration abandons the open requests whose branch is already gone.
- **The policies follow the branch only while the request is under review.** Reopen and revert no longer match them; submitting does.
- **`completed` on a merge check is set for a reported result too.** It is empty while the check is pending or running.
- **A failed merge stops the automatic merge until the next approval.** The history records it.
- **A change window that closes before an automatic merge is recorded**, while the request still waits for it. The requester is notified, and `change_request_window_closed` is emitted.
- **The change request page warns when an automatic merge has stopped**, after a failed merge or a closed window.
- **A completed or abandoned change request keeps the check results it ended with.** Its checks no longer run, a later change to the policies does not change what its page shows, and a report on it is refused.
- **A new change window needs new approvals.** Moving the window makes the reviews stale, and the history records **Window changed**. The window is stored to the second, as the form shows it.
- **A completed or abandoned change request is read-only**, except its tags and comments.
- **A merge keeps the record of what it changed.** The Changes tab still shows the changes and their comment threads after the branch is deleted. A migration fills the record for completed requests whose branch still exists.
- Internal: the change window state is an enum, the change request model holds every status guard, the templates read states from the model and the choice sets, a test checks the state machine against the documented transition table and its invariants, and browser tests cover eight journeys of a requester, a reviewer and a viewer, with their tools pinned in `uv.lock`.
- Internal: a development stack in `dev/stack/` runs NetBox with netbox-branching, its worker, a second NetBox for the browser tests and a webhook receiver. `make up`, `make seed`, `make test` and `make e2e` drive it, and the seed plugin and the developer guide are in the repository. The NetBox configuration of CI moves from `testing/` to `dev/ci/`. The stack is for development only, and its ports listen on localhost.
- Internal: Greptile reviews the pull requests, with its configuration in `.greptile/`.

### Fixed

- **A double click on Resolve or Reopen no longer undoes it.** The button sends the state it asks for.
- **A result for a registered check is refused** by the REST API and the edit form. A user with `change_mergecheck` could mark a failing check as passed.
- **A check that no longer applies does not block the merge**, and the change request page does not show it.
- **The REST API records the caller as the requester of a new change request.** A caller could name a colleague, approve the change as a reviewer, or have an automatic merge run as somebody else.
- **A repeated notification is dated when it is raised again**, so it sorts with the new ones.
- **An abandoned change request is no longer listed as ready to merge.** Every status change now refreshes the cached columns of the list, and a migration repairs the requests abandoned before.
- **A change request stays on the branch it was opened for.** The edit form and the REST API let it move to another branch, which carried the approvals over to changes nobody reviewed.

### Documentation

- The README starts with a 50-second video of the plugin.
- The README is shorter: features in groups, installation before the documentation, and only the main documentation pages.
- The lifecycle table shows that a merge completes a request that is not approved when the merge gate is off.
- `AGENTS.md` maps the architecture for contributors and coding agents: where each state lives, the explicit-state rules, and the test strategy.

## 0.8.0 - 2026-11-21

### Upgrading

- **Migrate every open branch.** This release adds a migration, so netbox-branching marks existing branches **Pending migrations** until you run **Migrate** on each one.

### Changed

- **A revert returns the change request to Draft.** Its reviews go stale, so it needs new reviews before the next merge.
- **A History tab lists each step of a change request**, with the user, the time and the reviewers that decided it. A migration copies the past merges and reverts from netbox-branching.
- **A review on the change request page shows when it was last updated**, not when it was created.

### Fixed

- **`protect_main` no longer blocks a branch merge or revert.** The authors of the changes no longer need `bypass_policy`.
- **`override_window` lets a merge run outside the change window.** Before, the merge job refused it, because it checked a request that a job does not have.

### Documentation

- The documentation site is built with zensical 0.1.3.
- The `protect_main` pages say that a custom script is checked like an edit in the interface. They said scripts were allowed.

## 0.7.0 - 2026-11-11

### Upgrading

- **Migrate every open branch.** This release adds migrations, so netbox-branching marks existing branches **Pending migrations** until you run **Migrate** on each one.
- **Grant `merge` on branches to requesters who use Merge automatically.** A request now merges itself only if its requester may merge the branch.
- **Review permissions ticked with the old custom action boxes.** They now grant what they say.
- **Delete event rules using "Change control: report a pre-merge check".** The action is removed.

### Changed

- **Opening a change request no longer writes to the database.** The merge gate names a policy that applies but is not attached, and the policies are matched again when a policy is created, enabled or edited.
- **A run of the checks reacts to its results once**, not once per result.
- **A group membership change refreshes only the requests whose rules name that group.**
- **`ChangeRequest.submit()` emits `change_request_submitted` itself**, so a script that submits a request announces it too.
- **Internal:** status transitions live in `lifecycle`, permission checks in `permissions`, signal receivers in `receivers/`, the staleness rule in one function, and the shared test helpers in `tests/base.py`.

### Fixed

- **An approval of an empty branch goes stale when the branch changes.** Before, it counted for ever, so the real change could be added after the approval.
- **The REST API refuses an edit of somebody else's review.** The form already did.
- **The REST API refuses a rewrite of somebody else's comment.** Anybody with the permission can still resolve a thread.
- **The buttons on a change request honour permission constraints**, such as `{"requester": "$user"}`, and the page shows only the allowed buttons.
- **A policy scoped to object types reads its conditions on those types only.**
- **A review can no longer be moved to another change request** over the REST API.
- **A completed or abandoned change request takes no new comment.**
- **The My Reviews widget no longer lists drafts.**
- **The custom action boxes on the NetBox 4.7 permission form work.** They are now `abandon`, `reopen`, `override_window` and `bypass`, and a migration repairs existing permissions.
- **A change request merges itself only if its requester may merge the branch.** The page says why when it cannot.

### Removed

- **The event rule action "Change control: report a pre-merge check".** An event rule sees one change at a time, so the check could stay green when it should block.

## 0.6.2 - 2026-11-10

### Fixed

- **A review submitted from the change request page fires its status event once.** When the review moved the status, `change_request_approved`, `change_request_rejected` or `change_request_review_requested` reached the event rules twice, a few milliseconds apart, so a webhook or a script ran twice for one transition. The checks also ran twice on approval. The review's own signal already recomputes the status, and the page computed it a second time from the change request it had loaded before the review was saved.
- **Two actions at the same moment no longer act on the same old status.** Two approvals at once, or a double click on Submit, announced the transition twice. An approval computed while the author abandoned the request brought it back as approved and mergeable, and an abandon or a return to draft read before a merge could overwrite Completed. Every status change now locks the change request row and reads its status again before it decides. The lock does not stop another transaction from adding a review, a check or a comment to the same request.

### Documentation

- The changelog has its own tab in the documentation site.

## 0.6.1 - 2026-11-10

### Fixed

- **The lifecycle event types can be picked on an event rule.** NetBox 4.7 builds its event rule forms before any plugin registers its event types, so `change_request_approved` and the other five were missing from the add, bulk edit and CSV import forms, although the REST API accepted them ([netbox#23652](https://github.com/netbox-community/netbox/issues/23652)). The plugin now makes these forms read the registered event types each time they are shown. This also brings back the event types of netbox-branching and of every other plugin.

### Changed

- CI runs the test suite against NetBox 4.7.0, the minimum, and 4.7.4, the latest release.
- CI lints with ruff 0.17.4.

### Documentation

- The README and the documentation home page no longer carry the "Not stable yet" warning.
- The documentation site is built with zensical 0.1.0.
- On the event rules page, the note about webhooks behind a corporate proxy is collapsed by default.

## 0.6.0 - 2026-10-09

0.6.x requires netbox-branching 1.2.2, and 0.5.x keeps running on any netbox-branching 1.2. Both run on NetBox 4.7. See the [compatibility matrix](https://antoinekh.github.io/netbox-change-control/compatibility/).

### Changed

- **Requires netbox-branching 1.2.2.** It moves a branch's conflict baseline to main's state on sync ([#640](https://github.com/netboxlabs/netbox-branching/issues/640)), so a field main changed before the sync is no longer flagged. The `no-conflicts` check, the conflict banner and the list column now read branching's conflicts directly, and agree with the branch page. The informational note about conflicts a sync had already reconciled is gone, because there are none left to report.
- Migration `0009` clears, once, the stale conflict flags recorded before the upgrade, which a later sync does not touch. A conflict where main changed the object after the last sync, or where the branch deletes an object main changed, is kept.

### Documentation

- Documentation cleanup and simplification.
- The conflicts page describes how a sync moves the baseline, and adds syncing as a way to resolve a conflict.
- The [compatibility matrix](https://antoinekh.github.io/netbox-change-control/compatibility/) lists the 0.6.x line, which requires netbox-branching 1.2.2. 0.5.x keeps any netbox-branching 1.2.
- The documentation site is built with zensical 0.0.62.

## 0.5.0 - 2026-09-03

0.5.x runs on NetBox 4.7, 0.4.x stays on NetBox 4.6, and no version of NetBox runs both. See the [compatibility matrix](https://antoinekh.github.io/netbox-change-control/compatibility/).

### Changed

- **Requires NetBox 4.7 and netbox-branching 1.2.** NetBox enforces the range itself, so an install on 4.6 refuses to start rather than failing later.
- **Webhook payloads lost `username` and `request_id`**, which NetBox 4.7 removed from the event context. Both values are still delivered, as `request.user` and `request.id`. Update any receiver reading the old names.
- CI runs against NetBox 4.7 only, on PostgreSQL 17, and on Python 3.12, 3.13 and 3.14, which are the three versions NetBox 4.7 supports.

### Added

- **An event rule can report a pre-merge check.** A new action type writes a check result onto the change request of the branch the event came from: no webhook, no pipeline, no code. The check must still be declared, in a policy's Checks field or in `required_external_checks`. Treat it as provisional: it reports only onto a change request which is already open, so a change made before that is missed, and the action may be removed in a later release. See [reporting a check without leaving NetBox](https://antoinekh.github.io/netbox-change-control/event-rules/#reporting-a-check-without-leaving-netbox).
- **A policy condition can read the transition, not just a value.** `{"attr": "status", "op": "changed"}` matches when the status moved, whatever it moved from; `unchanged` is the inverse; and `snapshots.prechange.status` reads one named side of the change. **Condition state** is unaffected and still governs plain attribute names. See [policy conditions](https://antoinekh.github.io/netbox-change-control/policy-conditions/).
- **A [compatibility matrix](https://antoinekh.github.io/netbox-change-control/compatibility/)**, saying which release runs on which NetBox. It lists the 0.4.x and 0.5.x lines only: releases before 0.4.0 are not recommended.

### Fixed

- **Every read of a review raised `TypeError` on Django 6.1.** `Review.from_db()` did not accept an argument 6.1 added, so nothing which loads a review worked: opening a change request, evaluating a policy, submitting a review. It now takes `**kwargs`.
- Migration `0008` records the `related_name` NetBox 4.7 added to the inherited `owner` field. It changes no data; without it `makemigrations --check` fails on every run.
- The search tests drive NetBox 4.7's deferred indexing themselves, rather than depending on whether a worker happens to be running.
- **A policy page issued one query per rule.** The rules table is built by hand, so it never received the column-derived prefetching NetBox applies to a list view. A policy with fifty rules cost fifty extra queries to open.

## 0.4.0 - 2026-09-01

### Changed

- Documentation moved to Zensical

## 0.3.0 - 2026-09-01

### Added

- **Return to draft.** A submitted change request can be pulled back out of review, by its author or anybody holding `change_changerequest`, from the page or `POST /change-requests/{id}/return-to-draft/`. The reviews are kept, and resubmitting picks up where it left off. Allowed from Approved too, so an author who spots a problem after approval need not race the merge; it only ever closes the merge gate.
- **Abandon** and **Reopen**, each behind its own permission (`abandon_changerequest`, `reopen_changerequest`), on the page and as `POST /change-requests/{id}/abandon/` and `/reopen/`. With **Submit for review** and **Return to draft** these are the four transitions a person makes; everything else is derived. `submit` is a REST action too, so an integration can drive the whole lifecycle now that `status` is read-only. [The lifecycle diagram](https://antoinekh.github.io/netbox-change-control/change-requests/#the-lifecycle) shows the rest.
- **Draft is a state the author holds** rather than one the evaluation computes. A review submitted against a draft moves nothing, and a request pulled back stays pulled back; without this, **Return to draft** would be undone by the next signal. Submitting is what leaves draft, matches the policies and notifies the reviewers.
- **The branch page shows its change request**: status, reference, what is outstanding and who can clear it, with a link. A branch with no change request is told it cannot merge until one is opened, with a button to open it, which is the case netbox-branching's merge form could only refuse.
- `branch_page_placement` decides where that panel sits: `right_page` for a card in the right-hand column, which is the default, `alerts` for a band across the top, both for both, `[]` for neither. Both render the same wording, so they cannot drift apart.
- **Global search** over change requests, policies, rules, reviews, checks and comments; the plugin registered no index at all before. A request is found by its reference first, so a ticket number finds the change it spawned, and one whose branch has been deleted is still found by the branch's name.
- A change comment can be **edited and deleted from the interface**. There was no view for either, so a typo in a review comment was permanent. Editing is restricted to the author, as a review is.

### Fixed

- **The policies governing a change request follow the branch.** They were matched at submission and never again, so an author could open a request on a low-risk branch, collect the light approval that attracted, then add the real change to the same branch and merge it under that approval. They are re-matched whenever the branch touches something new, and the merge gate re-matches for itself.
- **A change request's status can no longer be set by hand.** It is derived, but it was writable on the bulk edit form and over the REST API, and Completed is terminal, so one bulk edit blocked a branch from merging for good. It is now read-only on the API and gone from the form.
- **Submit for review** requires `change_changerequest`. It checked nothing, so any signed-in user could push somebody else's draft into review, attaching its policies and announcing the event.
- **The REST API no longer lets a caller forge the author of a change comment.** `author` was writable, so any token holding `add_changecomment` could fake a colleague's sign-off in the discussion a reviewer reads before approving. It is now always the caller, matching `reviewer` on a review.
- **Automatic merge no longer queues two jobs for one branch.** Becoming mergeable can be reached by two routes in one write, and the second arrival still saw Approved because the first had only queued. The second job then failed with "not ready to merge" on a change that had gone through. Auto-merge refuses to queue while a merge for that branch is pending, scheduled or running.
- **Check results reach the changelog.** They were written with a queryset update, which fires no `post_save`, so a required check going from failed to passed left no entry. A re-run finding the same answer still writes nothing.
- Every built-in check reports **skipped** on a change request whose branch is gone. `threads-resolved` failed instead, because threads outlive the branch, so a change nobody can merge was marked blocked for ever.
- A reply to a reply is flattened into its thread on every path. The flattening ran in `clean()`, which the REST serializer discards, so a reply posted over the API was stored as a grandchild and rendered nowhere at all.
- A change comment can no longer name a change in another request's branch, which was invisible on the tab it belonged to while blocking a request it did not describe, and one naming a change that no longer exists reports a validation error rather than a server error.
- Renaming a branch updates the name stored on its change request, which is what the branch filter and the search read, so a renamed branch could not be found by the name shown on its own page.
- List pages no longer offer **Import**, and reviews and merge checks no longer offer **Add** or **Edit Selected**. The plugin routes none of those and NetBox rendered them with `None` as their target, so clicking one gave a 404.
- Four badges used `text-bg-grey`, which NetBox does not define, so they rendered with no background. A test now checks every badge colour against the set NetBox ships.
- The review form opens on the reviewer's standing decision. It reset it to **Approve**, so a reviewer amending a **Request changes** was silently offered an approval.
- A review's own page says whether it has gone stale, and the Changes tab formats timestamps the way the rest of the interface does.
- The second line of the reconciled-conflicts and change-window alerts sits under the sentence it explains rather than beside it. An alert lays its direct children out in a row, so the detail was rendered as a column of its own.

### Changed

- **The change request list no longer gets slower as it gets longer.** **Conflicts** and **Ready to merge** were computed per row, about five hundred queries for a page of fifty. Both now read a cached field refreshed on the events that move them, the split the plugin already makes for `status`: a cache for display and filtering, never for a decision. The merge gate and the change request page still recompute in full. Both columns are now sortable and filterable, and **Reviews** no longer costs a query per row.
- **One user action refreshes a change request once**, not once per policy. A request governed by three policies recomputed its status and ran every check four times for an identical answer. Nothing is deferred past the commit.
- **A rule names its groups rather than expanding them into members.** A group of fifteen printed fifteen usernames on every rule it satisfied, burying the approval counts that are the point of the panel, and went stale as people joined and left. An empty group is still called out by name, because such a rule can never be satisfied.
- All four lifecycle actions sit on the control bar beside Edit and Delete. Submit and Abandon sat in the Applied policies card, where they read as something to do with the policies; that card now carries only policies.
- **Reopening an abandoned request returns it to Draft** rather than straight to review: its reviews may be stale and its policies may have moved while it was set aside.
- The **Conflicts** column matches netbox-branching: a red octagon when there are conflicts, a dash when there are none.
- Packaging: the build no longer pulls `setuptools-scm`, which it never read because the version is written by hand, and the package declares `Development Status :: 4 - Beta`, which is what the README says in prose.
- CI installs the plugin editable, so the tests that compare a documentation page against the code can find that page. A plain install copies the package into `site-packages` with no `docs/` beside it, and those tests could only error there.
- [Permissions](https://antoinekh.github.io/netbox-change-control/permissions/) is a complete reference, with a test comparing it against the models, and there is an [administration guide](https://antoinekh.github.io/netbox-change-control/admin-guide/). The README warns that the plugin is below 1.0. `docs/api.md`, `docs/design.md` and `docs/checks.md` are corrected: a wrong policy filter, a wrong value for requesting changes, a permission that does not exist, and two of the moments checks run.

### Removed

- **The policy binding table defines no permissions.** Django creates four for every model and no view reads any of them, so granting `delete_changerequestpolicy` to detach a policy by hand only got the binding back at the next re-match. Change the policy's scope instead.
- `ChangeRequestPolicy.matched` and `created`, and `Policy.applies_to_all_object_types`, none of which anything read. `matched` was always true, so the filter reading it was a no-op and the **Auto** badge it drove appeared on every policy.
- The `lock_matched_policies` setting, documented but read nowhere, so turning it off changed nothing. Nothing can attach or detach a policy by hand, which is what it claimed to control.
- `ReviewBulkEditForm`, used by no view, and the `INTERVAL_*` re-exports in `jobs.py`, referenced by nothing.

## 0.2.0 - 2026-08-27

### Added

- A `ref` field on a change request, for a ticket id or change number. Shown in the list, searchable, filterable and in the REST API.
- **Condition state** on a policy. Conditions now read both sides of a change by default, so `status == active` catches an object being switched off as well as one being switched on. Set it to `after` or `before` to narrow that back.

### Fixed

- Pre-merge checks stayed **pending** until somebody pressed Re-run. Attaching or detaching a policy now runs them.
- The approval panel repeated in prose what its own table already showed.

## 0.1.0 - 2026-08-27

First release. Policy-driven change control and mandatory review for NetBox branches.

- Policies carrying rules that set a minimum number of approvals and who may give them, attached to a change request automatically from the object types the branch touches, and locked against its author.
- Optional conditions narrowing a policy on the values of the changed objects.
- Rules requiring zero approvals, for changes gated by their checks alone.
- Change requests, one per branch, with status, priority and a change window.
- Reviews, one decision per reviewer, and comment threads anchored to individual changed objects.
- A merge gate registered with netbox-branching, so a blocked branch cannot merge and does not offer the button.
- Pre-merge checks gating the merge independently of the reviews. Four built in; more can be registered in process or reported from a pipeline over the REST API.
- Policies, rather than configuration, decide which checks apply.
- Change windows with an override permission, and automatic merging once every gate is satisfied.
- `protect_main`, refusing writes outside a branch, optionally scoped to named models.
- Stale approvals, dropped when the branch moves on, and policy re-evaluation when rules or group membership change.
- Conflicts with main judged against what the branch has actually seen.
- Change requests that outlive their branch, keeping the reviews, threads and results.
- Six lifecycle events on NetBox's event pipeline, reviewer notifications, and a **My Reviews** dashboard widget.

See [the documentation](https://antoinekh.github.io/netbox-change-control/) for how any of it works.
