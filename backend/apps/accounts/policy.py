"""Sensitive settings changed by one admin and approved by another, with a 24-hour caution on every
administrator's dashboard and an email to every administrator.

First setting: which email domains user accounts may have (EmailDomainPolicy).
"""
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mass_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.models import audit

from .models import AdminNotice, EmailDomainPolicy, Membership, SettingChange, User

log = logging.getLogger("security")
NOTICE_HOURS = 24
REQUEST_DAYS = 7
DOMAIN = re.compile(r"^(\*\.)?([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class PolicyError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------------------------------ domain rule
def clean_domains(raw):
    """"AdenShop.mw, *.adenshop.mw\nexample.com" -> sorted unique lower-case list. Raises on a bad entry."""
    items = raw if isinstance(raw, list) else re.split(r"[\s,;]+", raw or "")
    out = []
    for d in items:
        d = str(d).strip().lower().lstrip("@").rstrip(".")
        if not d:
            continue
        if not DOMAIN.match(d):
            raise PolicyError(f"'{d}' isn't a domain. Use a form like adenshop.mw or *.adenshop.mw.")
        if d not in out:
            out.append(d)
    return sorted(out)


def domain_allowed(email, rule):
    """rule: {"allow_any": bool, "allowed_domains": [...]}. A blank email is always allowed."""
    if not email or rule.get("allow_any", True):
        return True
    domain = email.rsplit("@", 1)[-1].strip().lower()
    for d in rule.get("allowed_domains") or []:
        if d.startswith("*."):
            if domain == d[2:] or domain.endswith(d[1:]):
                return True
        elif domain == d:
            return True
    return False


def check_email(org, email):
    """Called whenever a user account is created or its email changed."""
    rule = EmailDomainPolicy.for_org(org).as_dict()
    if not domain_allowed(email, rule):
        allowed = ", ".join(rule["allowed_domains"]) or "none yet"
        raise PolicyError(f"Email addresses must use an allowed domain ({allowed}). "
                          "Organization admins can change this in Users & roles, with a second admin's approval.")


def users_outside(org, rule):
    return [u.username for u in User.objects.filter(organization=org, is_active=True).exclude(email="")
            if not domain_allowed(u.email, rule)]


def describe(rule):
    if rule.get("allow_any", True):
        return "Any email domain is allowed"
    return "Only these email domains: " + (", ".join(rule.get("allowed_domains") or []) or "(none)")


# ------------------------------------------------------------------------------------------ admins
def is_org_admin(user):
    return user.is_active and user.has_org_perm("org.admin")


def administrators(org):
    """Everyone who administers the organization or a branch of it: org admins and branch admins."""
    ms = Membership.objects.filter(is_active=True, role__is_active=True, user__is_active=True,
                                   user__organization=org).select_related("role", "user")
    users = {}
    for m in ms:
        p = m.role.permissions
        if "*" in p or "org.admin" in p or "branch.admin" in p:
            users[m.user_id] = m.user
    return list(users.values())


def is_administrator(user):
    return user.is_active and (user.has_org_perm("org.admin") or any(
        user.has_branch_perm(m.branch, "branch.admin") for m in user.memberships.filter(is_active=True, branch__isnull=False)))


def _name(u):
    return (u.get_full_name() or u.username) if u else ""


# ------------------------------------------------------------------------------------------ notices + email
def warn_admins(org, *, title, body, change=None, hours=NOTICE_HOURS):
    """A caution on every administrator's dashboard for `hours`, and the same text by email to each of them."""
    notice = AdminNotice.objects.create(organization=org, title=title, body=body, change=change,
                                        expires_at=timezone.now() + timedelta(hours=hours))
    admins = administrators(org)
    with_email = [a for a in admins if a.email]
    link = settings.FRONTEND_URL.rstrip("/") + "/#/office/users"
    sender = settings.DEFAULT_FROM_EMAIL
    subject = f"[{org.name}] Caution: {title}"
    text = (f"{body}\n\nSee it in the back office: {link}\n\n"
            f"You get this because you are an administrator of {org.name}. "
            f"This caution also shows on administrators' dashboards for {hours} hours.")

    def send():
        try:
            sent = send_mass_mail([(subject, text, sender, [a.email]) for a in with_email], fail_silently=False)
            AdminNotice.objects.filter(pk=notice.pk).update(emailed_to=sent)
        except Exception:  # the change itself stands; the failure is logged and shown on the notice
            log.exception("Could not email administrators about %s", title)

    transaction.on_commit(send)
    notice.admins_total, notice.admins_without_email = len(admins), len(admins) - len(with_email)
    return notice


def active_notices(org):
    return AdminNotice.objects.filter(organization=org, expires_at__gt=timezone.now())


# ------------------------------------------------------------------------------------------ change requests
def expire_old(org):
    SettingChange.objects.filter(organization=org, status="pending", expires_at__lte=timezone.now()) \
        .update(status="expired")


def pending(org, kind="email_domains"):
    expire_old(org)
    return SettingChange.objects.filter(organization=org, kind=kind, status="pending").first()


@transaction.atomic
def request_email_policy(*, by, allow_any, domains, reason):
    if not is_org_admin(by):
        raise PolicyError("Only organization admins can change the email domain rule.", 403)
    org = by.organization
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise PolicyError("Say why this change is needed (at least a few words).")
    proposed = {"allow_any": bool(allow_any), "allowed_domains": [] if allow_any else clean_domains(domains)}
    if not proposed["allow_any"] and not proposed["allowed_domains"]:
        raise PolicyError("List at least one allowed domain, or tick 'Allow any email domain'.")
    current = EmailDomainPolicy.for_org(org).as_dict()
    if proposed == current:
        raise PolicyError("That is already the rule.")
    if pending(org):
        raise PolicyError("A change to this rule is already waiting for approval. Approve, reject or cancel it first.")
    change = SettingChange.objects.create(organization=org, kind="email_domains", current=current, proposed=proposed,
                                          reason=reason[:300], requested_by=by,
                                          expires_at=timezone.now() + timedelta(days=REQUEST_DAYS))
    outside = users_outside(org, proposed)
    audit("setting.change_requested", organization=org, actor=by, obj=change, kind="email_domains",
          current=describe(current), proposed=describe(proposed), reason=reason)
    warn_admins(org, change=change, title="Email domain rule change waiting for approval",
                body=(f"{_name(by)} asked to change who can have a user account by email address.\n"
                      f"Now: {describe(current)}.\nProposed: {describe(proposed)}.\nReason: {reason}\n"
                      + (f"{len(outside)} existing user(s) would be outside the new rule: {', '.join(outside[:10])}"
                         f"{'…' if len(outside) > 10 else ''}.\n" if outside else "")
                      + "Another organization admin must approve it before it takes effect."))
    return change


@transaction.atomic
def decide(change, *, by, approve, note=""):
    change = SettingChange.objects.select_for_update().get(pk=change.pk)
    org = change.organization
    expire_old(org)
    change.refresh_from_db()
    if change.status != "pending":
        raise PolicyError(f"This request is already {change.get_status_display().lower()}.")
    if not is_org_admin(by) or by.organization_id != org.pk:
        raise PolicyError("Only organization admins can approve or reject this.", 403)
    if by.pk == change.requested_by_id:
        raise PolicyError("Another organization admin has to approve your own request.", 403)
    note = (note or "").strip()
    if not approve and not note:
        raise PolicyError("Say why you are rejecting it.")
    change.status = "approved" if approve else "rejected"
    change.decided_by, change.decided_at, change.decision_note = by, timezone.now(), note[:300]
    change.save(update_fields=["status", "decided_by", "decided_at", "decision_note", "updated_at"])
    if approve:
        p = EmailDomainPolicy.for_org(org)
        p.allow_any, p.allowed_domains = change.proposed["allow_any"], change.proposed["allowed_domains"]
        p.changed_by, p.approved_by = change.requested_by, by
        p.save()
    audit(f"setting.change_{change.status}", organization=org, actor=by, obj=change, kind=change.kind,
          proposed=describe(change.proposed), requested_by=change.requested_by.username, note=note)
    if approve:
        warn_admins(org, change=change, title="Email domain rule changed",
                    body=(f"The rule for user email addresses has changed.\nWas: {describe(change.current)}.\n"
                          f"Now: {describe(change.proposed)}.\nRequested by {_name(change.requested_by)} "
                          f"({change.reason}); approved by {_name(by)}{f' ({note})' if note else ''}."))
    else:
        warn_admins(org, change=change, title="Email domain rule change rejected",
                    body=(f"{_name(by)} rejected {_name(change.requested_by)}'s request to change the email domain "
                          f"rule to: {describe(change.proposed)}.\nReason: {note}\nThe rule stays: {describe(change.current)}."))
    return change


@transaction.atomic
def cancel(change, *, by):
    change = SettingChange.objects.select_for_update().get(pk=change.pk)
    if change.status != "pending":
        raise PolicyError(f"This request is already {change.get_status_display().lower()}.")
    if change.requested_by_id != by.pk:
        raise PolicyError("Only the person who asked for it can cancel it.", 403)
    change.status = "cancelled"
    change.save(update_fields=["status", "updated_at"])
    audit("setting.change_cancelled", organization=change.organization, actor=by, obj=change, kind=change.kind)
    AdminNotice.objects.filter(change=change, expires_at__gt=timezone.now()).update(expires_at=timezone.now())
    warn_admins(change.organization, change=change, title="Email domain rule change cancelled",
                body=(f"{_name(by)} cancelled their request to change the email domain rule to: "
                      f"{describe(change.proposed)}.\nNothing changed: {describe(change.current)}."))
    return change
