from django import forms
from django.contrib.auth.forms import PasswordChangeForm, UserCreationForm
from django.contrib.auth.password_validation import validate_password
from django.db.models import Q

from core.forms import StyledFormMixin

from .models import DEPARTMENTS, User

DEPARTMENT_CHOICES = [("", "Select department")] + [(d, d) for d in DEPARTMENTS]


def _authenticate_by_identifier(identifier, password):
    """Look up an active user by username or email (case-insensitive) and verify password."""
    user = User.objects.filter(Q(username__iexact=identifier) | Q(email__iexact=identifier)).first()
    if user is None or not user.check_password(password):
        return None
    return user


class LearnerLoginForm(StyledFormMixin, forms.Form):
    identifier = forms.CharField(
        label="Username or email",
        widget=forms.TextInput(attrs={"placeholder": "Your username or email", "autofocus": True}),
    )
    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput(attrs={"placeholder": "••••••••"}),
    )
    remember_me = forms.BooleanField(required=False, initial=True, label="Remember me")

    def clean(self):
        cleaned = super().clean()
        identifier = (cleaned.get("identifier") or "").strip()
        password = cleaned.get("password") or ""
        if not identifier or not password:
            return cleaned
        user = _authenticate_by_identifier(identifier, password)
        if user is None:
            raise forms.ValidationError("Incorrect username/email or password. Please try again.")
        if not user.is_active:
            raise forms.ValidationError("This account is inactive. Please contact your administrator.")
        if user.is_trainer:
            raise forms.ValidationError(
                "This account belongs to the Trainer or Administrator portal. Please change portal to sign in."
            )
        self.user = user
        return cleaned


class AdminLoginForm(StyledFormMixin, forms.Form):
    identifier = forms.CharField(
        label="Company email or username",
        widget=forms.TextInput(attrs={"placeholder": "admin@capacityconnect.in", "autofocus": True}),
    )
    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput(attrs={"placeholder": "••••••••"}),
    )

    def clean(self):
        cleaned = super().clean()
        identifier = (cleaned.get("identifier") or "").strip()
        password = cleaned.get("password") or ""
        if not identifier or not password:
            return cleaned
        user = _authenticate_by_identifier(identifier, password)
        if user is None:
            raise forms.ValidationError("Invalid administrator email/username or password.")
        if not user.is_active:
            raise forms.ValidationError("This administrator account is inactive.")
        if not user.is_portal_admin:
            raise forms.ValidationError(
                "Administrator privileges are required for this portal. Please use the Learner or Trainer portal."
            )
        self.user = user
        return cleaned


class RegisterForm(StyledFormMixin, UserCreationForm):
    department = forms.ChoiceField(choices=DEPARTMENT_CHOICES)

    class Meta:
        model = User
        fields = ["first_name", "last_name", "username", "email", "department", "designation"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ["first_name", "last_name", "email"]:
            self.fields[name].required = True
        for name in ["username", "password1", "password2"]:
            self.fields[name].help_text = ""
        self.fields["first_name"].widget.attrs.update(placeholder="First name", autofocus=True)
        self.fields["last_name"].widget.attrs.update(placeholder="Last name")
        self.fields["username"].widget.attrs.update(placeholder="Choose a username")
        self.fields["email"].widget.attrs.update(placeholder="you@company.com")
        self.fields["designation"].widget.attrs.update(placeholder="e.g. Software Engineer")
        self.fields["password1"].widget.attrs.update(placeholder="Minimum 6 characters")
        self.fields["password2"].widget.attrs.update(placeholder="Re-enter password")

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists. Please sign in instead.")
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data["email"]
        user.role = User.Role.LEARNER
        if not user.employee_id:
            user.employee_id = User.next_employee_id()
        if commit:
            user.save()
        return user


class ForgotPasswordEmailForm(StyledFormMixin, forms.Form):
    email = forms.EmailField(
        label="Registered learner email",
        widget=forms.EmailInput(attrs={"placeholder": "you@company.com", "autofocus": True}),
    )


class VerifyOTPResetForm(StyledFormMixin, forms.Form):
    otp = forms.CharField(
        label="6-digit OTP code",
        max_length=6,
        min_length=6,
        widget=forms.TextInput(
            attrs={
                "placeholder": "Enter 6-digit OTP",
                "inputmode": "numeric",
                "autocomplete": "one-time-code",
                "autofocus": True,
            }
        ),
    )
    new_password1 = forms.CharField(
        label="New password",
        widget=forms.PasswordInput(attrs={"placeholder": "Minimum 6 characters"}),
    )
    new_password2 = forms.CharField(
        label="Confirm new password",
        widget=forms.PasswordInput(attrs={"placeholder": "Re-enter new password"}),
    )

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_otp(self):
        otp = (self.cleaned_data.get("otp") or "").strip()
        if not otp.isdigit() or len(otp) != 6:
            raise forms.ValidationError("Please enter a valid 6-digit numeric OTP.")
        return otp

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("new_password1")
        p2 = cleaned.get("new_password2")
        if p1 and p2:
            if p1 != p2:
                self.add_error("new_password2", "The two password fields didn't match.")
            else:
                validate_password(p2, user=self.user)
        return cleaned


class ProfileForm(StyledFormMixin, forms.ModelForm):
    department = forms.ChoiceField(choices=DEPARTMENT_CHOICES)

    class Meta:
        model = User
        fields = ["first_name", "last_name", "email", "employee_id", "department", "designation", "bio"]
        widgets = {"bio": forms.Textarea(attrs={"rows": 4, "placeholder": "Tell colleagues about your role and interests"})}


class StyledPasswordChangeForm(StyledFormMixin, PasswordChangeForm):
    pass
