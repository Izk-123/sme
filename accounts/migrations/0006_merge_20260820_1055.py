# accounts/migrations/0006_merge_20260820_1055.py
"""
Merge migration for the two 0005 branches.

  accounts/0005_identitydocument_document_photo.py
      adds IdentityDocument.document_photo.

  accounts/0005_notificationpreference_email_enabled_and_more.py
      adds NotificationPreference.email_enabled / sms_enabled /
      whatsapp_enabled.

Both branch from 0004_notificationpreference_userpreference and were
created the same day (2026-08-18), but they were never merged into a
single migration. Without this file, `migrate` refuses to run with
"Conflicting migrations detected" (two leaf nodes in the graph).

Downstream files in the chain:

  * 0006_userprofile_email_verified            (forks off 0005_id)
  * 0007_merge_20260820_1102                   (reconciles 0006_merge
                                                 with 0006_email_verified)
  * 0008_remove_notificationpreference_email_enabled_and_more
      undoes the three channel flags; they were superseded by
      NotificationPreference.email_notifications / push_notifications.

If you regenerate this with `makemigrations --merge`, Django emits
exactly the content below: an empty operations list and both parents.
"""
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0005_identitydocument_document_photo"),
        ("accounts", "0005_notificationpreference_email_enabled_and_more"),
    ]

    operations = [
    ]