from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.views.generic import View
from netbox.views import generic
from utilities.views import ViewTab, register_model_view

from netbox_change_control import forms
from netbox_change_control.choices import ChangesSource
from netbox_change_control.diffs import build_change_rows
from netbox_change_control.models import ChangeComment, ChangeRequest
from netbox_change_control.permissions import (
    ADD_COMMENT_PERMISSION,
    CHANGE_COMMENT_PERMISSION,
    VIEW_CHANGEDIFF_PERMISSION,
    may_view_diffs,
    own_statements,
    restricted_or_404,
    save_if_permitted,
)

from .reviews import review_form_context

__all__ = (
    'AddChangeCommentView',
    'ChangeCommentDeleteView',
    'ChangeCommentEditView',
    'ChangeRequestChangesView',
    'ResolveChangeCommentView',
)


#
# Changes tab: per-object discussion on the branch diff
#


@register_model_view(ChangeRequest, 'changes')
class ChangeRequestChangesView(generic.ObjectView):
    """
    Show every object the branch touches, each with its own comment thread.

    A Review states a position on the whole request. A comment here raises a concern about
    one specific object, which is what a reviewer needs to give actionable feedback.

    The review form is on this page only, so a review always covers the changes it was read from.
    """

    queryset = ChangeRequest.objects.all()
    template_name = 'netbox_change_control/changerequest_changes.html'
    tab = ViewTab(
        label=_('Changes'),
        # Count threads, not comments. Resolution is a property of a thread, so counting
        # every unresolved row also counted replies, including replies on threads that were
        # already resolved. The badge then disagreed with the banner on the page itself.
        badge=lambda obj: obj.change_comments.filter(parent__isnull=True, resolved=False).count() or None,
        permission=VIEW_CHANGEDIFF_PERMISSION,
    )

    def get_extra_context(self, request, instance):
        review_form = review_form_context(request, instance)
        source = instance.changes_source
        # NetBox checks the tab permission only to show the tab, not on this page.
        if source == ChangesSource.BRANCH:
            hidden = not may_view_diffs(request.user, instance.branch)
        else:
            hidden = not request.user.has_perm(VIEW_CHANGEDIFF_PERMISSION)
        if hidden:
            return {'changes_hidden': True, 'rows': [], 'orphaned_threads': []}

        changes = instance.changes()
        attribute_rows = build_change_rows(changes)
        comments = instance.change_comments.select_related('author').order_by('created', 'pk')

        # A thread belongs to an object, whichever source shows that object.
        shown = {(change.object_type_id, change.object_id) for change in changes}
        threads = {}
        orphaned = []
        for comment in comments:
            if comment.parent_id is not None:
                continue
            thread = {'comment': comment, 'replies': []}
            if (comment.object_type_id, comment.object_id) in shown:
                threads.setdefault((comment.object_type_id, comment.object_id), []).append(thread)
            else:
                # No row shows its object. It is still part of the record, so it is shown apart.
                orphaned.append(thread)
        by_id = {thread['comment'].pk: thread for group in (*threads.values(), orphaned) for thread in group}
        for comment in comments:
            if comment.parent_id and (thread := by_id.get(comment.parent_id)):
                thread['replies'].append(comment)

        rows = []
        for change in changes:
            object_threads = threads.get((change.object_type_id, change.object_id), [])
            rows.append(
                {
                    'diff': change,
                    'attributes': attribute_rows[change.pk],
                    'threads': object_threads,
                    'open_count': sum(1 for thread in object_threads if not thread['comment'].resolved),
                }
            )

        return {
            **review_form,
            'rows': rows,
            'orphaned_threads': orphaned,
            'changes_source': source,
            'last_merge': instance.last_merge if source == ChangesSource.MERGE else None,
            'branch_deleted': instance.branch_deleted,
            'can_comment': (instance.is_open and request.user.has_perm(ADD_COMMENT_PERMISSION)),
            'can_resolve': request.user.has_perm(CHANGE_COMMENT_PERMISSION),
            'open_threads': instance.change_comments.filter(parent__isnull=True, resolved=False).count(),
        }


@register_model_view(ChangeComment, 'edit')
class ChangeCommentEditView(generic.ObjectEditView):
    """
    Edit a comment.

    An ordinary user may edit only their own, for the same reason a review may only be edited
    by its reviewer: a comment is a statement attributed to a person, and rewriting somebody
    else's puts words in their mouth in the record a reviewer reads before approving. A
    superuser may edit any.

    Deleting is not narrowed the same way. That follows NetBox's own model, where a permission
    covers every object of its type unless an object permission constrains it.
    """

    queryset = ChangeComment.objects.all()
    form = forms.ChangeCommentForm

    def get_queryset(self, request):
        return own_statements(super().get_queryset(request), request.user, 'author')


@register_model_view(ChangeComment, 'delete')
class ChangeCommentDeleteView(generic.ObjectDeleteView):
    queryset = ChangeComment.objects.all()


class AddChangeCommentView(View):
    """
    Post a comment on one changed object, or a reply within an existing thread.
    """

    def post(self, request, pk):
        from netbox_branching.models import ChangeDiff

        change_request = restricted_or_404(ChangeRequest.objects.all(), request.user, 'view', pk=pk)

        if not request.user.has_perm(ADD_COMMENT_PERMISSION):
            messages.error(request, _('You do not have permission to comment on changes.'))
            return redirect(change_request.get_absolute_url())
        if not may_view_diffs(request.user, change_request.branch):
            messages.error(request, _('You do not have permission to view the changes in this branch.'))
            return redirect(change_request.get_absolute_url())

        text = (request.POST.get('text') or '').strip()
        if not text:
            messages.error(request, _('A comment cannot be empty.'))
            return redirect(self._changes_url(change_request))

        diff = get_object_or_404(ChangeDiff, pk=request.POST.get('change_diff'), branch=change_request.branch)
        parent = None
        if parent_id := request.POST.get('parent'):
            parent = ChangeComment.objects.filter(pk=parent_id, change_request=change_request).first()

        comment = ChangeComment(
            change_request=change_request,
            change_diff=diff,
            parent=parent,
            author=request.user,
            text=text,
        )
        try:
            comment.full_clean()
        except ValidationError as e:
            for error in e.messages:
                messages.error(request, error)
            return redirect(self._changes_url(change_request))
        if not save_if_permitted(request.user, ADD_COMMENT_PERMISSION, comment, comment.save):
            messages.error(request, _('You do not have permission to comment on this change request.'))
            return redirect(self._changes_url(change_request))

        messages.success(request, _('Comment posted.'))
        return redirect(f'{self._changes_url(change_request)}#comment-{comment.pk}')

    @staticmethod
    def _changes_url(change_request):
        return reverse('plugins:netbox_change_control:changerequest_changes', args=[change_request.pk])


class ResolveChangeCommentView(View):
    """
    Resolve a thread, or reopen it.

    The form names the state it asks for rather than toggling, so a double click or a second
    reviewer acting on the same stale page does not undo the first.
    """

    def post(self, request, pk):
        comment = restricted_or_404(ChangeComment.objects.all(), request.user, 'view', pk=pk, parent__isnull=True)
        resolved = {'true': True, 'false': False}.get(request.POST.get('resolved'))

        if not request.user.has_perm(CHANGE_COMMENT_PERMISSION, comment):
            messages.error(request, _('You do not have permission to resolve threads.'))
        elif resolved is None:
            messages.error(request, _('Choose whether to resolve the thread or reopen it.'))
        elif comment.resolved != resolved:
            comment.snapshot()
            comment.resolved = resolved
            comment.save(update_fields=['resolved'])

        return redirect(
            reverse(
                'plugins:netbox_change_control:changerequest_changes',
                args=[comment.change_request_id],
            )
        )
