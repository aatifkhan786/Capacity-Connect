import re

from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone

AVATAR_COLORS = ["#4f46e5", "#0891b2", "#059669", "#d97706", "#db2777", "#7c3aed", "#2563eb", "#dc2626"]

DEPARTMENTS = [
    "Administration",
    "Finance",
    "Human Resources",
    "Information Technology",
    "Operations",
    "Research & Development",
    "Sales & Marketing",
    "Training & Development",
]


class User(AbstractUser):
    class Role(models.TextChoices):
        LEARNER = "learner", "Learner"
        TRAINER = "trainer", "Trainer"
        ADMIN = "admin", "Administrator"

    role = models.CharField(max_length=20, choices=Role.choices, default=Role.LEARNER)
    department = models.CharField(max_length=100, blank=True)
    designation = models.CharField(max_length=100, blank=True)
    employee_id = models.CharField(max_length=30, blank=True)
    bio = models.TextField(blank=True)

    class Meta:
        ordering = ["first_name", "last_name", "username"]

    def __str__(self):
        return self.display_name

    @property
    def display_name(self):
        return self.get_full_name() or self.username

    @property
    def initials(self):
        if self.first_name or self.last_name:
            return f"{self.first_name[:1]}{self.last_name[:1]}".upper()
        return self.username[:2].upper()

    @property
    def avatar_color(self):
        return AVATAR_COLORS[sum(map(ord, self.username)) % len(AVATAR_COLORS)]

    @property
    def is_portal_admin(self):
        return self.is_superuser or self.role == self.Role.ADMIN

    @property
    def is_trainer(self):
        return self.is_portal_admin or self.role == self.Role.TRAINER

    @classmethod
    def next_employee_id(cls):
        nums = []
        for eid in cls.objects.exclude(employee_id="").values_list("employee_id", flat=True):
            m = re.match(r"^EMP(\d+)$", (eid or "").strip().upper())
            if m:
                nums.append(int(m.group(1)))
        nxt = max(nums, default=1000) + 1
        while cls.objects.filter(employee_id=f"EMP{nxt}").exists():
            nxt += 1
        return f"EMP{nxt}"


class PasswordResetOTP(models.Model):
    """6-digit one-time password reset token for Learner accounts."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="reset_otps")
    email = models.EmailField()
    code_hash = models.CharField(max_length=128)
    attempts = models.PositiveSmallIntegerField(default=0)
    is_used = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"OTP for {self.email}"

    def is_expired(self):
        return timezone.now() >= self.expires_at
