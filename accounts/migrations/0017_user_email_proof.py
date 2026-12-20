from django.db import migrations, models
from django.db.models import Q


def copy_proof(apps, schema_editor):
    """Move the flag from profile to user. If two accounts had proven one address, the first keeps it."""
    User = apps.get_model("accounts", "User")
    Profile = apps.get_model("accounts", "UserProfile")
    seen, dropped = set(), 0
    for profile in Profile.objects.filter(email_address_verified=True).select_related("user").order_by("id"):
        key = profile.user.email_normalized
        if not key:
            continue
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        User.objects.filter(pk=profile.user_id).update(email_address_verified=True)
    if dropped:
        print(f"\n  {dropped} duplicate proven email(s) left unproven; those owners must re-confirm.")


class Migration(migrations.Migration):
    # 0016_alter_invitation_options_and_more is the actual tip of the
    # accounts graph at this point. The previous draft of this file had
    # a literal "REPLACE_WITH_YOUR_LATEST_ACCOUNTS_MIGRATION" placeholder,
    # which made `migrate` abort with NodeNotFoundError.
    dependencies = [("accounts", "0016_alter_invitation_options_and_more")]

    operations = [
        migrations.AddField(
            "user", "email_address_verified",
            models.BooleanField(default=False, help_text="The email address itself was proven. WhatsApp verification never sets this."),
        ),
        migrations.RunPython(copy_proof, migrations.RunPython.noop),
        migrations.AddConstraint(
            "user",
            models.UniqueConstraint(
                fields=["email_normalized"], condition=Q(email_address_verified=True) & ~Q(email_normalized=""),
                name="uniq_proven_email",
            ),
        ),
        migrations.RemoveField("userprofile", "email_address_verified"),
    ]