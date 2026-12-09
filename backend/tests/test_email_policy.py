import pytest
from django.core import mail

from apps.accounts.models import AdminNotice, EmailDomainPolicy, User
from apps.accounts.policy import clean_domains, domain_allowed

pytestmark = pytest.mark.django_db
URL = "/api/security/email-policy/"


def ask(c, **body):
    return c.post(URL, {"allow_any": False, "allowed_domains": ["adenshop.example"], "reason": "Company emails only",
                        **body}, format="json")


def change_id(c):
    return c.get(URL).data["pending"]["id"]


def act(c, cid, action, note=""):
    return c.post(f"/api/security/changes/{cid}/{action}/", {"note": note}, format="json")


def test_domain_rules():
    assert clean_domains(" AdenShop.example, *.co.mw\n@other.org ") == ["*.co.mw", "adenshop.example", "other.org"]
    with pytest.raises(Exception):
        clean_domains("*.mw")  # a whole country suffix is too broad
    rule = {"allow_any": False, "allowed_domains": ["adenshop.example", "*.co.mw"]}
    assert domain_allowed("a@adenshop.example", rule) and domain_allowed("b@shop.co.mw", rule)
    assert not domain_allowed("c@gmail.com", rule) and domain_allowed("", rule)
    assert domain_allowed("c@gmail.com", {"allow_any": True})


def test_change_needs_a_second_admin_and_warns_every_admin(demo, client_for, django_capture_on_commit_callbacks):
    owner, admin2 = client_for("owner"), client_for("admin2")
    assert ask(client_for("ll_admin")).status_code == 403  # branch admins see it but can't change it
    assert ask(owner, reason="").status_code == 400
    assert ask(owner, allowed_domains=["not a domain"]).status_code == 400
    with django_capture_on_commit_callbacks(execute=True):
        r = ask(owner)
    assert r.status_code == 201 and r.data["pending"]["proposed_text"].startswith("Only these email domains")
    assert EmailDomainPolicy.for_org(User.objects.get(username="owner").organization).allow_any  # not yet in force
    # Every administrator (org and branch admins with an email) gets the caution by email and on the dashboard.
    to = sorted(a for m in mail.outbox for a in m.to)
    assert to == ["admin2@adenshop.example", "bt_admin@adenshop.example", "ll_admin@adenshop.example",
                  "owner@adenshop.example"] and "Caution" in mail.outbox[0].subject
    notes = client_for("ll_admin").get("/api/admin-notices/").data
    assert notes[0]["title"] == "Email domain rule change waiting for approval"
    assert client_for("ll_cash1").get("/api/admin-notices/").data == []  # cashiers don't see admin cautions
    assert ask(owner).status_code == 400  # one pending request at a time

    cid = change_id(owner)
    assert act(owner, cid, "approve").status_code == 403  # not your own request
    assert act(client_for("ll_admin"), cid, "approve").status_code == 403  # org admins only
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        r = act(admin2, cid, "approve", "Checked with the owner")
    assert r.status_code == 200 and r.data["allow_any"] is False and r.data["allowed_domains"] == ["adenshop.example"]
    assert len(mail.outbox) == 4 and "changed" in mail.outbox[0].subject
    n = AdminNotice.objects.filter(title="Email domain rule changed").get()
    assert 23.9 < (n.expires_at - n.created_at).total_seconds() / 3600 <= 24  # shown for 24 hours

    # Now in force for new and edited users.
    r = owner.post("/api/users/", {"username": "newbie", "first_name": "New", "password": "Str0ng-pass-2026!",
                                   "email": "newbie@gmail.com"}, format="json")
    assert r.status_code == 400 and "allowed domain" in str(r.data["email"])
    r = owner.post("/api/users/", {"username": "newbie", "first_name": "New", "password": "Str0ng-pass-2026!",
                                   "email": "newbie@adenshop.example"}, format="json")
    assert r.status_code == 201, r.data


def test_reject_and_cancel(demo, client_for, django_capture_on_commit_callbacks):
    owner, admin2 = client_for("owner"), client_for("admin2")
    ask(owner)
    cid = change_id(owner)
    assert act(admin2, cid, "reject").status_code == 400  # a reason is needed
    with django_capture_on_commit_callbacks(execute=True):
        assert act(admin2, cid, "reject", "Staff use personal emails").status_code == 200
    assert "rejected" in mail.outbox[-1].subject
    assert client_for("owner").get(URL).data["allow_any"] is True
    ask(owner)
    cid = change_id(owner)
    assert act(admin2, cid, "cancel").status_code == 403  # only the requester cancels
    r = act(owner, cid, "cancel")
    assert r.status_code == 200 and r.data["pending"] is None and r.data["history"][0]["status"] == "cancelled"
