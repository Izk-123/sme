"""
Core forms.

Notification preferences moved to `accounts` together with the
`accounts.NotificationPreference` model (see core/models.py docstring).
`NotificationSettingsForm` was deleted when that move happened; the
"Settings > Notifications" screen is now served by accounts. Only the
shared widget-styling mixin stays here, because other core forms rely on
it.
"""
from django import forms


class BootstrapFormMixin:
    """
    Adds Bootstrap's form-control / form-select / form-check-input
    classes to every widget.

    Inherit it FIRST so its __init__ runs before the base form's:

        class MyForm(BootstrapFormMixin, forms.Form):
            ...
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