# Reviews

A review is one reviewer's position on the whole change request: **approve**, **request changes**, or **comment**.

The form is at the end of the **Changes** tab, below the changes it covers. The change request page and its **Reviews** tab link to it with **Review the changes**.

If you see a note instead of the link, it tells you why: the request is closed, you opened it yourself, your account lacks the review permission, or you may not view the changes of the branch.

A reviewer holds at most one review per change request. Submitting again replaces the previous decision rather than adding a second one.

!!! note

    A user cannot review their own change request, and requesting changes requires a comment. Both are enforced on the model. Only the requester is blocked: a user who made changes in the branch, but did not open the request, can review it.

A review records which branch state it was made against, and it also covers the change window: a new window makes it stale, as a new change in the branch does. Submitting the form always refreshes that snapshot, because pressing submit restates your position.

A review covers the branch and the change window as the Changes tab showed them. If one of them changed since you opened the tab, the review is refused, and the tab opens again with the current changes: check them, and submit your review again. The form keeps the decision and the comment that you entered. The REST API shows no page, so a review sent there covers the branch as it is at that moment.

Editing a review any other way, such as correcting a typo through the object edit form or a bulk edit, deliberately does **not** refresh it. Otherwise an incidental edit would silently revalidate a stale approval against branch content the reviewer never saw. Changing the decision does refresh it, since that is a genuine restatement.

## Reviewing individual changes

The **Changes** tab lists every object the branch touches, with its changed attributes side by side: the original value and the value in this branch.

![Changes tab](img/changes-tab.png)

Once the branch has merged, the tab shows the changes **as merged**, with the time and the user of the merge. The plugin keeps a record of each merge, so the changes and their comment threads stay readable after the branch is deleted, and a merge done again after a revert keeps its own record. A branch deleted before any merge leaves only the comment threads.

Related objects are shown by name, not by database id. A branch diff stores them as raw primary keys, so an unresolved row would read `provider 2 -> 3`, which tells a reviewer nothing. The tab renders that as `CenturyLink (#2) -> Comcast (#3)`, keeping the id for traceability. An object that no longer exists shows as `#7 (deleted)`. Lookups are batched per model, so a large diff costs one query per related model rather than one per value.

Each object carries its own comment thread, so a reviewer can raise a concern about one circuit rather than the whole request. Others reply in the thread, and a thread is resolved once it is dealt with. Replies are one level deep: a reply to a reply joins the same thread, which keeps a discussion readable.

The tab badge counts unresolved **threads**, not comments, so it always matches the banner on the page and the `threads-resolved` check. Resolution belongs to a thread: the flag is ignored on a reply, and resolving a thread closes it whatever its replies say.

The `threads-resolved` check can block the merge while any thread remains open.

## Editing a review

A reviewer may edit their own review, to correct a comment or change their decision. They cannot edit anybody else's; a superuser can.

The edit form exposes only the decision, the comment and tags. The reviewer and the change request are deliberately not editable, because a review is one person's statement about one change request and reassigning either would forge somebody else's position.

The REST API enforces the same thing from the other direction: `reviewer` is read-only and always the caller, so a token cannot post an approval attributed to somebody else. Naming another user is not an error; the review is simply recorded as yours.

This form shows no changes, so a new decision covers only what the review already covered. If the branch or the change window changed since the review, a new decision is refused: submit the review again on the Changes tab. A corrected comment is always accepted while the request is open.

The reviews of a completed or abandoned request are part of its record: they cannot be edited or deleted, by anybody.

## Markdown in comments

Every free-text field people write into supports Markdown, rendered with NetBox's own filter:

| Field | Where |
|---|---|
| Review comment | The review form on the Changes tab |
| Change comment and replies | The Changes tab |
| Description and comments | The change request and policy forms |
