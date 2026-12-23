from django.utils.translation import gettext_lazy as _
from netbox.views import generic
from utilities.views import register_model_view

from netbox_change_control import forms
from netbox_change_control.choices import ReviewDecisionChoices
from netbox_change_control.models import ChangeRequest, Review
from netbox_change_control.permissions import ADD_REVIEW_PERMISSION, may_view_diffs, own_statements
from netbox_change_control.policy import review_snapshot_time

__all__ = (
    'ReviewDeleteView',
    'ReviewEditView',
    'ReviewView',
    'keep_refused_review',
    'review_eligibility',
    'review_form_context',
    'review_link_context',
)


# NetBoxTable always renders an edit/delete/changelog actions column, so every model with a
# table needs these routes registered or the table fails to render with NoReverseMatch.


@register_model_view(Review)
class ReviewView(generic.ObjectView):
    queryset = Review.objects.select_related('reviewer', 'change_request')


@register_model_view(Review, 'edit')
class ReviewEditView(generic.ObjectEditView):
    """
    Edit a review.

    A review is a personal statement, so an ordinary user may edit only their own. Without
    this, anyone holding change_review could turn a colleague's "request changes" into an
    approval, which is the whole gate defeated by one form post.
    """

    queryset = Review.objects.all()
    form = forms.ReviewEditForm

    def get_queryset(self, request):
        return own_statements(super().get_queryset(request), request.user, 'reviewer')


@register_model_view(Review, 'delete')
class ReviewDeleteView(generic.ObjectDeleteView):
    queryset = Review.objects.all()


def review_eligibility(request, change_request):
    """
    Return (can_review, reason).

    The reason is rendered in place of the link to the review form, so a hidden form never
    leaves the user guessing why they cannot act.
    """
    if refusal := change_request.review_refusal:
        return False, refusal
    if change_request.requester_id == request.user.pk:
        return False, _(
            'You opened this change request, so you cannot review it. Sign in as one of the '
            'users listed under "May approve" on the change request page.'
        )
    if not request.user.has_perm(ADD_REVIEW_PERMISSION):
        return False, _('You do not have permission to review change requests.')
    if not may_view_diffs(request.user, change_request.branch):
        return False, _('You do not have permission to view the changes in this branch, so you cannot review them.')
    return True, ''


def _refused_review_key(change_request):
    return f'netbox_change_control.refused_review.{change_request.pk}'


def keep_refused_review(request, change_request):
    """
    Keep what the reviewer typed for the next Changes tab, which a redirect loses.
    """
    request.session[_refused_review_key(change_request)] = {
        'decision': request.POST.get('decision', ''),
        'comment': request.POST.get('comment', ''),
    }


def review_link_context(request, change_request):
    """
    What a page needs to link to the review form, or to say why the user has none.
    """
    can_review, reason = review_eligibility(request, change_request)
    return {'can_review': can_review, 'review_blocked_reason': reason}


def review_form_context(request, change_request):
    """
    What the review form on the Changes tab needs.

    Call it before the page reads the changes: whatever moves in between is then shown but not
    covered, so the review is refused rather than given on something unseen.
    """
    refused = request.session.pop(_refused_review_key(change_request), None)
    context = review_link_context(request, change_request)
    if not context['can_review']:
        return context

    branch_state = review_snapshot_time(change_request.branch)
    # The request was read before the state, so its window may be older than the one the state covers.
    change_request.refresh_from_db(fields=ChangeRequest.WINDOW_FIELDS)
    own_review = change_request.reviews.filter(reviewer=request.user).first()
    return {
        **context,
        'branch_state': branch_state,
        'own_review': own_review,
        'shown_review': refused or own_review,
        'decision_choices': ReviewDecisionChoices.CHOICES,
    }
