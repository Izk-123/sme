from django import forms

from .models import NotificationSetting


class BootstrapFormMixin:
    """
    Adds Bootstrap's form-control / form-select / form-check-input classes to
    every widget. Inherit it FIRST: class MyForm(BootstrapFormMixin, forms.Form).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            widget = field.widget
            existing = widget.attrs.get("class", "")
            if isinstance(widget, (forms.CheckboxInput, forms.RadioSelect, forms.CheckboxSelectMultiple)):
                css_class = "form-check-input"
            elif isinstance(widget, (forms.Select, forms.SelectMultiple)):
                css_class = "form-select"
            else:
                css_class = "form-control"
            widget.attrs["class"] = f"{existing} {css_class}".strip()


class NotificationSettingsForm(BootstrapFormMixin, forms.ModelForm):
    """Per-user, per-business notification choices (SRS ENG-09)."""

    class Meta:
        model = NotificationSetting
        fields = ["daily_summary", "summary_in_app", "summary_email", "sale_alerts"]
        labels = {
            "daily_summary": "Daily summary",
            "summary_in_app": "Show the summary in the app",
            "summary_email": "Email me the summary",
            "sale_alerts": "Tell me when staff record a sale",
        }