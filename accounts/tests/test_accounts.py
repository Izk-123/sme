from django.contrib.messages import get_messages
from django.core import signing
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from accounts import services
from accounts.forms import AcceptInvitationForm, SignupForm
from accounts.models import Invitation, Membership, PhoneNumber, Role, User, UserProfile
from accounts.verification import SIGNING_SALT, CHANNEL_WHATSAPP, read_token, make_verification_token
from organizations.models import Organization
from subscriptions.models import SubscriptionPlan

PASSWORD = "Str0ng-and-long-pass!"
GENERIC = "That phone, email, username or password isn't right. Check it and try again."


def make_owner(username, *, email="", phone=None, verified_email=False, org=None):
    user = User.objects.create_user(username=username, email=email, password=PASSWORD)
    UserProfile.objects.create(user=user, first_name=username, email_address_verified=verified_email, email_verified=verified_email)
    if phone:
        PhoneNumber.objects.create(user=user, number=phone, is_primary=True)
    org = org or Organization.objects.create(name=f"{username} shop")
    Membership.objects.create(user=user, organization=org, role=Role.get_system("owner"))
    return user, org


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        SubscriptionPlan.objects.get_or_create(slug="free", defaults={"name": "Free", "price_monthly": 0, "max_users": 3})

    def setUp(self):
        cache.clear()

    def login_error(self, identifier, password=PASSWORD):
        response = self.client.post(reverse("login"), {"username": identifier, "password": password})
        return response, [str(e) for e in response.context["form"].non_field_errors()] if response.context else []


class SignInTests(Base):
    def test_sign_in_with_phone_email_and_username_in_any_form(self):
        make_owner("Alice", email="Alice@Example.com", phone="0881234567")
        for identifier in ["+265 88 123 4567", "881234567", "alice@example.com", "ALICE@EXAMPLE.COM", "alice", "ALICE"]:
            self.client.logout()
            response = self.client.post(reverse("login"), {"username": identifier, "password": PASSWORD})
            self.assertEqual(response.status_code, 302, identifier)

    def test_wrong_password_and_missing_account_give_the_same_message(self):
        make_owner("alice")
        _, wrong_password = self.login_error("alice", "nope")
        _, missing = self.login_error("nobody", "nope")
        self.assertEqual(wrong_password, [GENERIC])
        self.assertEqual(missing, [GENERIC])

    def test_five_failures_lock_the_identifier_and_success_resets_it(self):
        make_owner("alice")
        for _ in range(5):
            self.login_error("alice", "nope")
        _, errors = self.login_error("alice")                  # correct password, but locked
        self.assertIn("Too many attempts", errors[0])
        cache.clear()
        for _ in range(3):
            self.login_error("alice", "nope")
        self.assertEqual(self.client.post(reverse("login"), {"username": "alice", "password": PASSWORD}).status_code, 302)
        self.client.logout()
        for _ in range(4):                                     # counter restarted after the success
            self.login_error("alice", "nope")
        self.assertEqual(self.client.post(reverse("login"), {"username": "alice", "password": PASSWORD}).status_code, 302)

    def test_two_accounts_with_the_same_unverified_email_use_their_own_password(self):
        make_owner("first", email="shared@example.com")
        User.objects.create_user("second", email="shared@example.com", password="Another-Str0ng-pw!")
        self.assertEqual(self.client.post(reverse("login"), {"username": "shared@example.com", "password": PASSWORD}).status_code, 302)
        self.client.logout()
        self.assertEqual(self.client.post(reverse("login"), {"username": "shared@example.com", "password": "Another-Str0ng-pw!"}).status_code, 302)


class VerificationTests(Base):
    def test_whatsapp_link_proves_the_phone_removes_other_claims_and_never_the_email(self):
        user, _ = make_owner("alice", email="a@example.com", phone="0881234567")
        other, _ = make_owner("bob", phone="0881234567")      # an unverified claim on the same number
        token = read_token(make_verification_token(user, CHANNEL_WHATSAPP, phone="+265881234567"))
        self.assertEqual(services.confirm_contact(token), "phone")

        phone = PhoneNumber.objects.get(user=user)
        profile = UserProfile.objects.get(user=user)
        self.assertTrue(phone.is_verified)
        self.assertTrue(profile.email_verified)
        self.assertFalse(profile.email_address_verified)
        self.assertFalse(PhoneNumber.objects.filter(user=other).exists())

    def test_signup_refused_for_a_verified_number_but_accepted_for_an_unverified_claim(self):
        owner, _ = make_owner("alice", phone="0881234567")
        data = {
            "username": "newshop", "first_name": "N", "last_name": "S", "business_name": "New", "business_type": "retail",
            "verification_channel": "whatsapp", "phone_number": "088 123 4567", "terms": "on",
            "password1": PASSWORD, "password2": PASSWORD,
        }
        self.assertTrue(SignupForm(data).is_valid())           # still only a claim
        PhoneNumber.objects.filter(user=owner).update(is_verified=True)
        form = SignupForm(data)
        self.assertFalse(form.is_valid())
        self.assertIn("phone_number", form.errors)


class TeamTests(Base):
    def test_switched_off_employee_is_signed_out_not_sent_to_create_a_business(self):
        owner, org = make_owner("alice")
        staff = User.objects.create_user("bob", password=PASSWORD)
        Membership.objects.create(user=staff, organization=org, role=Role.get_system("cashier"), is_active=False)
        self.client.post(reverse("login"), {"username": "bob", "password": PASSWORD})
        response = self.client.get(reverse("post_login_router"), follow=True)
        self.assertRedirects(response, reverse("login"))
        self.assertIn("switched off", " ".join(str(m) for m in get_messages(response.wsgi_request)))

    def test_invited_employee_cannot_choose_a_weak_password(self):
        owner, org = make_owner("alice")
        invitation = services.create_invitation(
            organization=org, role=Role.get_system("cashier"), invited_by=owner, full_name="Bob", phone="0991234567",
        )
        form = AcceptInvitationForm(
            {"username": "bob.cashier", "password1": "12345678", "password2": "12345678"}, invitation=invitation,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("password1", form.errors)

    def test_invitations_count_as_seats_so_the_plan_limit_holds(self):
        owner, org = make_owner("alice")                         # 1 active member, plan allows 3
        for n in range(2):
            services.create_invitation(organization=org, role=Role.get_system("cashier"), invited_by=owner,
                                       full_name=f"P{n}", phone=f"09912345{n}0")
        with self.assertRaises(services.InvitationError):
            services.create_invitation(organization=org, role=Role.get_system("cashier"), invited_by=owner,
                                       full_name="Extra", phone="0881111111")

    def test_a_user_of_one_business_cannot_edit_another_businesss_team(self):
        _, org_a = make_owner("alice")
        staff = User.objects.create_user("bob", password=PASSWORD)
        membership = Membership.objects.create(user=staff, organization=org_a, role=Role.get_system("cashier"))
        make_owner("carol")
        self.client.post(reverse("login"), {"username": "carol", "password": PASSWORD})
        self.assertEqual(self.client.get(reverse("team_member_edit", args=[membership.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("toggle_employee_active", args=[membership.pk])).status_code, 404)