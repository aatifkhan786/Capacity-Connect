import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from assessments.models import Attempt
from core.services import badges_for, level_for, points_for
from courses.models import Certificate, Enrollment
from courses.services import attach_course_stats
from knowledge.models import Post

from .decorators import admin_required
from .forms import (
    AdminLoginForm,
    ForgotPasswordEmailForm,
    LearnerLoginForm,
    ProfileForm,
    RegisterForm,
    StyledPasswordChangeForm,
    VerifyOTPResetForm,
)
from .models import DEPARTMENTS, PasswordResetOTP, User

AUTH_BACKEND = "django.contrib.auth.backends.ModelBackend"


def _home_for(user):
    return "core:dashboard" if user.is_trainer else "core:home"


def _safe_next_url(request, candidate=None):
    target = candidate if candidate is not None else (request.POST.get("next") or request.GET.get("next") or "")
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return target
    return ""


def _unique_username_from_email(email):
    local = (email.split("@", 1)[0] or "learner").lower()
    base = re.sub(r"[^a-z0-9._-]", "", local)[:24] or "learner"
    username, idx = base, 2
    while User.objects.filter(username__iexact=username).exists():
        username = f"{base}{idx}"
        idx += 1
    return username


def _send_learner_otp(user):
    PasswordResetOTP.objects.filter(user=user, is_used=False).update(is_used=True)
    otp_code = f"{secrets.randbelow(900000) + 100000}"
    PasswordResetOTP.objects.create(
        user=user,
        email=user.email,
        code_hash=make_password(otp_code),
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    subject = "Capacity Connect — Password Reset OTP"
    body = (
        f"Hello {user.display_name},\n\n"
        f"Your 6-digit OTP to reset your Capacity Connect learner password is: {otp_code}\n\n"
        "This code expires in 10 minutes. If you did not request a password reset, you can ignore this email.\n"
    )
    send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)
    return otp_code


def auth_gateway(request):
    if request.user.is_authenticated:
        return redirect(_home_for(request.user))
    next_url = _safe_next_url(request)
    trainer_count = User.objects.filter(
        role=User.Role.TRAINER, is_active=True, email__iendswith="@capacityconnect.in"
    ).count()
    return render(request, "accounts/gateway.html", {"next": next_url, "trainer_count": trainer_count})


def learner_login(request):
    if request.user.is_authenticated:
        return redirect(_home_for(request.user))
    next_url = _safe_next_url(request)
    form = LearnerLoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.user, backend=AUTH_BACKEND)
        if not form.cleaned_data.get("remember_me"):
            request.session.set_expiry(0)
        else:
            request.session.set_expiry(1209600)
        return redirect(next_url or _home_for(form.user))
    return render(
        request,
        "accounts/login.html",
        {
            "form": form,
            "next": next_url,
            "google_enabled": bool(settings.GOOGLE_OAUTH_CLIENT_ID and settings.GOOGLE_OAUTH_CLIENT_SECRET),
        },
    )


def trainer_login(request):
    if request.user.is_authenticated:
        return redirect(_home_for(request.user))
    next_url = _safe_next_url(request)
    verified_trainers = list(
        User.objects.filter(role=User.Role.TRAINER, is_active=True, email__iendswith="@capacityconnect.in")
    )
    if request.method == "POST":
        trainer_id = (request.POST.get("trainer_id") or "").strip()
        trainer = None
        if trainer_id:
            try:
                trainer = User.objects.filter(
                    pk=trainer_id,
                    role=User.Role.TRAINER,
                    is_active=True,
                    email__iendswith="@capacityconnect.in",
                ).first()
            except Exception:
                trainer = None
        if trainer is not None:
            login(request, trainer, backend=AUTH_BACKEND)
            messages.success(request, f"Welcome back, {trainer.display_name}! Signed in as verified trainer.")
            return redirect(next_url or "core:dashboard")
        messages.error(request, "Selected company trainer account could not be verified.")
    return render(
        request,
        "accounts/trainer_login.html",
        {"verified_trainers": verified_trainers, "next": next_url},
    )


def admin_login(request):
    if request.user.is_authenticated:
        return redirect(_home_for(request.user))
    next_url = _safe_next_url(request)
    form = AdminLoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.user, backend=AUTH_BACKEND)
        return redirect(next_url or "core:dashboard")
    return render(request, "accounts/admin_login.html", {"form": form, "next": next_url})


class PasswordChangeView(auth_views.PasswordChangeView):
    template_name = "accounts/password_change.html"
    form_class = StyledPasswordChangeForm
    success_url = reverse_lazy("core:dashboard")

    def form_valid(self, form):
        messages.success(self.request, "Your password has been updated.")
        return super().form_valid(form)


def register(request):
    if request.user.is_authenticated:
        return redirect(_home_for(request.user))
    next_url = _safe_next_url(request)
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user, backend=AUTH_BACKEND)
        messages.success(
            request, f"Welcome to Capacity Connect, {user.first_name}! Start by exploring the course catalog."
        )
        return redirect(next_url or _home_for(user))
    return render(
        request,
        "accounts/register.html",
        {
            "form": form,
            "next": next_url,
            "google_enabled": bool(settings.GOOGLE_OAUTH_CLIENT_ID and settings.GOOGLE_OAUTH_CLIENT_SECRET),
        },
    )


def forgot_password(request):
    if request.user.is_authenticated:
        return redirect("core:dashboard")
    form = ForgotPasswordEmailForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].strip().lower()
        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user is None:
            messages.error(request, "No active Learner account was found with that email address.")
        elif user.is_trainer:
            messages.error(
                request,
                "OTP password reset is available only for Learner accounts. Trainers and Administrators should contact portal support.",
            )
        else:
            try:
                _send_learner_otp(user)
            except Exception:
                messages.error(
                    request,
                    "Could not send the OTP email. Please check SMTP configuration in .env or try again later.",
                )
                return render(request, "accounts/forgot_password.html", {"form": form})
            request.session["otp_reset_email"] = user.email
            if not (settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD):
                messages.info(
                    request,
                    "SMTP is not configured in .env yet — the 6-digit OTP was printed to the Django server console for local testing.",
                )
            else:
                messages.success(request, f"A 6-digit OTP has been sent to {user.email}.")
            return redirect("accounts:reset_password_verify")
    return render(request, "accounts/forgot_password.html", {"form": form})


def reset_password_verify(request):
    if request.user.is_authenticated:
        return redirect("core:dashboard")
    email = request.session.get("otp_reset_email")
    if not email:
        messages.info(request, "Enter your registered learner email to receive a 6-digit OTP.")
        return redirect("accounts:forgot_password")

    user = User.objects.filter(
        email__iexact=email, role=User.Role.LEARNER, is_superuser=False, is_active=True
    ).first()
    if user is None:
        request.session.pop("otp_reset_email", None)
        messages.error(request, "Learner account not found or ineligible for OTP reset.")
        return redirect("accounts:forgot_password")

    if request.method == "POST" and request.POST.get("action") == "resend":
        try:
            _send_learner_otp(user)
            if not (settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD):
                messages.info(
                    request,
                    "SMTP is not configured in .env yet — a new 6-digit OTP was printed to the Django server console.",
                )
            else:
                messages.success(request, f"A new 6-digit OTP has been sent to {user.email}.")
        except Exception:
            messages.error(request, "Could not resend the OTP email. Please check SMTP settings.")
        return redirect("accounts:reset_password_verify")

    form = VerifyOTPResetForm(request.POST or None, user=user)
    if request.method == "POST" and form.is_valid():
        record = PasswordResetOTP.objects.filter(user=user, is_used=False).first()
        if record is None or record.is_expired():
            messages.error(request, "This OTP has expired or is invalid. Please request a new one.")
        elif record.attempts >= 5:
            record.is_used = True
            record.save(update_fields=["is_used"])
            messages.error(request, "Too many invalid OTP attempts. Please request a new OTP.")
        elif not check_password(form.cleaned_data["otp"], record.code_hash):
            record.attempts += 1
            record.save(update_fields=["attempts"])
            remaining = max(5 - record.attempts, 0)
            form.add_error("otp", f"Incorrect OTP. {remaining} attempt(s) remaining.")
        else:
            user.set_password(form.cleaned_data["new_password2"])
            user.save(update_fields=["password"])
            record.is_used = True
            record.save(update_fields=["is_used"])
            request.session.pop("otp_reset_email", None)
            messages.success(request, "Your password has been reset. You can now sign in.")
            return redirect("accounts:learner_login")

    return render(request, "accounts/reset_password_verify.html", {"form": form, "email": user.email})


def google_login(request):
    if request.user.is_authenticated:
        return redirect("core:dashboard")
    if not (settings.GOOGLE_OAUTH_CLIENT_ID and settings.GOOGLE_OAUTH_CLIENT_SECRET):
        messages.error(request, "Google OAuth is not configured. Please check GOOGLE_OAUTH_CLIENT_ID and SECRET in .env.")
        return redirect("accounts:learner_login")

    state = secrets.token_urlsafe(32)
    request.session["google_oauth_state"] = state
    next_url = _safe_next_url(request)
    if next_url:
        request.session["google_oauth_next"] = next_url
    else:
        request.session.pop("google_oauth_next", None)

    redirect_uri = request.build_absolute_uri(reverse("accounts:google_callback"))
    params = urllib.parse.urlencode(
        {
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "openid email profile",
            "access_type": "online",
            "prompt": "select_account",
            "state": state,
        }
    )
    return redirect(f"https://accounts.google.com/o/oauth2/v2/auth?{params}")


def google_callback(request):
    if request.user.is_authenticated:
        return redirect("core:dashboard")
    if request.GET.get("error"):
        messages.warning(request, "Google sign-in was cancelled.")
        return redirect("accounts:learner_login")

    expected_state = request.session.pop("google_oauth_state", None)
    received_state = request.GET.get("state")
    code = request.GET.get("code")
    next_url = _safe_next_url(request, request.session.pop("google_oauth_next", ""))

    if not expected_state or expected_state != received_state or not code:
        messages.error(request, "Invalid or expired Google authentication state. Please try again.")
        return redirect("accounts:learner_login")

    redirect_uri = request.build_absolute_uri(reverse("accounts:google_callback"))
    token_payload = urllib.parse.urlencode(
        {
            "code": code,
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode("utf-8")

    try:
        token_req = urllib.request.Request(
            "https://oauth2.googleapis.com/token",
            data=token_payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urllib.request.urlopen(token_req, timeout=15) as resp:
            token_data = json.loads(resp.read().decode("utf-8"))
        access_token = token_data.get("access_token")
        if not access_token:
            raise ValueError("Missing access token")

        info_req = urllib.request.Request(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        with urllib.request.urlopen(info_req, timeout=15) as resp:
            profile_data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, ValueError, json.JSONDecodeError):
        messages.error(request, "Could not complete Google sign-in. Please verify your OAuth redirect URI and try again.")
        return redirect("accounts:learner_login")

    email = (profile_data.get("email") or "").strip().lower()
    if not email or not profile_data.get("email_verified"):
        messages.error(request, "Your Google account must have a verified email address.")
        return redirect("accounts:learner_login")

    user = User.objects.filter(email__iexact=email).first()
    if user is not None:
        if user.is_trainer:
            messages.error(
                request,
                "This email is registered as a Trainer or Administrator. Please sign in through the Trainer or Admin portal.",
            )
            return redirect("accounts:login")
        if not user.is_active:
            messages.error(request, "Your account is inactive. Please contact your administrator.")
            return redirect("accounts:learner_login")
        created = False
    else:
        user = User(
            username=_unique_username_from_email(email),
            email=email,
            first_name=(profile_data.get("given_name") or "")[:150],
            last_name=(profile_data.get("family_name") or "")[:150],
            employee_id=User.next_employee_id(),
            role=User.Role.LEARNER,
        )
        user.set_unusable_password()
        user.save()
        created = True

    login(request, user, backend=AUTH_BACKEND)
    if created:
        messages.success(
            request,
            f"Welcome to Capacity Connect, {user.display_name}! You can set your department anytime in Profile Settings.",
        )
    else:
        messages.success(request, f"Signed in with Google as {user.display_name}.")
    return redirect(next_url or _home_for(user))


@login_required
def profile(request, username=None):
    if username is None:
        return redirect("core:dashboard")
    person = get_object_or_404(User, username=username)
    enrollments = list(Enrollment.objects.filter(user=person).select_related("course", "course__category"))
    courses = attach_course_stats([e.course for e in enrollments], person)
    points = points_for([person.pk])[person.pk]
    attempts = list(Attempt.objects.filter(user=person))
    context = {
        "person": person,
        "is_me": person == request.user,
        "courses": courses,
        "completed": [c for c in courses if c.my_enrollment and c.my_enrollment.is_completed],
        "certificates": Certificate.objects.filter(user=person).select_related("course"),
        "points": points,
        "level": level_for(points),
        "badges": badges_for(person),
        "avg_score": round(sum(a.score for a in attempts) / len(attempts)) if attempts else None,
        "posts": Post.objects.filter(author=person)[:5],
    }
    return render(request, "accounts/profile.html", context)


@login_required
def profile_edit(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Profile updated.")
        return redirect("core:dashboard")
    return render(request, "accounts/profile_edit.html", {"form": form})


@admin_required
def user_list(request):
    users = User.objects.all()
    q = request.GET.get("q", "").strip()
    role = request.GET.get("role", "")
    dept = request.GET.get("department", "")
    if q:
        users = users.filter(
            Q(username__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(email__icontains=q)
        )
    if role:
        users = users.filter(role=role)
    if dept:
        users = users.filter(department=dept)
    page = Paginator(users, 15).get_page(request.GET.get("page"))
    ids = [u.pk for u in page]
    points = points_for(ids)
    enrolled, completed = {}, {}
    for uid, done in Enrollment.objects.filter(user_id__in=ids).values_list("user_id", "completed_at"):
        enrolled[uid] = enrolled.get(uid, 0) + 1
        if done:
            completed[uid] = completed.get(uid, 0) + 1
    for u in page:
        u.points = points[u.pk]
        u.num_enrolled = enrolled.get(u.pk, 0)
        u.num_completed = completed.get(u.pk, 0)
    return render(
        request,
        "accounts/user_list.html",
        {
            "page": page,
            "q": q,
            "role": role,
            "department": dept,
            "roles": User.Role.choices,
            "departments": DEPARTMENTS,
        },
    )


@admin_required
@require_POST
def user_set_role(request, pk):
    person = get_object_or_404(User, pk=pk)
    role = request.POST.get("role")
    if role in User.Role.values and person != request.user:
        person.role = role
        person.save(update_fields=["role"])
        messages.success(request, f"{person.display_name} is now a {person.get_role_display()}.")
    else:
        messages.error(request, "You cannot change that role.")
    return redirect(request.META.get("HTTP_REFERER") or "accounts:users")
