"""API for the email domain rule and its two-admin approval, and the administrators' caution notices.

GET  /api/security/email-policy/                 rule, pending request, history, what I may do
POST /api/security/email-policy/                 {allow_any, allowed_domains, reason} -> request a change
POST /api/security/changes/<id>/approve/         {note}
POST /api/security/changes/<id>/reject/          {note}
POST /api/security/changes/<id>/cancel/
GET  /api/admin-notices/                         cautions for administrators (last 24 h)
"""
from rest_framework.decorators import api_view
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

from . import policy
from .models import EmailDomainPolicy, SettingChange


def _err(e):
    if e.status == 403:
        raise PermissionDenied(str(e))
    raise ValidationError({"detail": str(e)})


def _change(c, me):
    return {"id": c.id, "kind": c.kind, "status": c.status, "status_label": c.get_status_display(),
            "current": c.current, "proposed": c.proposed, "current_text": policy.describe(c.current),
            "proposed_text": policy.describe(c.proposed), "reason": c.reason,
            "requested_by": policy._name(c.requested_by), "requested_at": c.created_at,
            "decided_by": policy._name(c.decided_by), "decided_at": c.decided_at, "decision_note": c.decision_note,
            "expires_at": c.expires_at, "mine": c.requested_by_id == me.pk,
            "outside_count": len(policy.users_outside(c.organization, c.proposed)) if c.status == "pending" else None}


def _state(request):
    me = request.user
    org = me.organization
    rule = EmailDomainPolicy.for_org(org)
    pend = policy.pending(org)
    admin = policy.is_org_admin(me)
    return {
        "allow_any": rule.allow_any, "allowed_domains": rule.allowed_domains, "text": policy.describe(rule.as_dict()),
        "changed_by": policy._name(rule.changed_by), "approved_by": policy._name(rule.approved_by),
        "changed_at": rule.updated_at if rule.changed_by_id else None,
        "pending": _change(pend, me) if pend else None,
        "history": [_change(c, me) for c in SettingChange.objects.filter(organization=org, kind="email_domains")
                    .exclude(status="pending").select_related("requested_by", "decided_by")[:20]],
        "users_outside": policy.users_outside(org, rule.as_dict()),
        "can_request": admin and pend is None,
        "can_decide": bool(admin and pend and pend.requested_by_id != me.pk),
        "org_admins": sum(1 for a in policy.administrators(org) if policy.is_org_admin(a)),
    }


@api_view(["GET", "POST"])
def email_policy(request):
    if not policy.is_administrator(request.user):
        raise PermissionDenied("Only administrators can see this.")
    if request.method == "POST":
        d = request.data
        try:
            policy.request_email_policy(by=request.user, allow_any=d.get("allow_any", True),
                                        domains=d.get("allowed_domains", []), reason=d.get("reason", ""))
        except policy.PolicyError as e:
            _err(e)
        return Response(_state(request), status=201)
    return Response(_state(request))


@api_view(["POST"])
def change_action(request, pk, action):
    c = SettingChange.objects.filter(pk=pk, organization=request.user.organization).first()
    if not c:
        raise NotFound("No such request.")
    try:
        if action == "approve":
            policy.decide(c, by=request.user, approve=True, note=request.data.get("note", ""))
        elif action == "reject":
            policy.decide(c, by=request.user, approve=False, note=request.data.get("note", ""))
        elif action == "cancel":
            policy.cancel(c, by=request.user)
        else:
            raise NotFound("Unknown action.")
    except policy.PolicyError as e:
        _err(e)
    return Response(_state(request))


@api_view(["GET"])
def admin_notices(request):
    """Cautions for administrators; everyone else gets an empty list."""
    me = request.user
    if not policy.is_administrator(me):
        return Response([])
    return Response([{"id": n.id, "level": n.level, "title": n.title, "body": n.body, "created_at": n.created_at,
                      "expires_at": n.expires_at, "emailed_to": n.emailed_to}
                     for n in policy.active_notices(me.organization)[:10]])
