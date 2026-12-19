from django import forms
from django.core.validators import RegexValidator

from core.forms import BootstrapFormMixin

from .phones import to_e164


class OtpRequestForm(BootstrapFormMixin, forms.Form):
    phone_number = forms.CharField(max_length=20, label="WhatsApp number", help_text="e.g. 088 123 4567")

    def clean_phone_number(self):
        e164 = to_e164(self.cleaned_data["phone_number"])
        if e164 is None:                       # a format check only: it reveals nothing about accounts
            raise forms.ValidationError("That doesn't look like a Malawi mobile number.")
        return e164


class OtpCodeForm(BootstrapFormMixin, forms.Form):
    code = forms.CharField(
        min_length=6, max_length=6, label="6-digit code",
        validators=[RegexValidator(r"^\d{6}$", "The code is 6 digits.")],
        widget=forms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "one-time-code"}),
    )


class DeletionRequestForm(BootstrapFormMixin, forms.Form):
    """Deleting an account is re-authenticated: password, or the username for Google-only accounts."""

    confirmation = forms.CharField(widget=forms.PasswordInput(render_value=False), label="Confirm it is you")
    close_business = forms.BooleanField(
        required=False, label="If I am the only owner of a business, close that business too",
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if not user.has_usable_password():
            self.fields["confirmation"].label = "Type your username to confirm"
            self.fields["confirmation"].widget = forms.TextInput()

    def clean_confirmation(self):
        value = self.cleaned_data["confirmation"]
        if self.user.has_usable_password():
            ok = self.user.check_password(value)
        else:
            ok = value.strip().lower() == self.user.username.lower()
        if not ok:
            raise forms.ValidationError("That doesn't match. Try again.")
        return value