from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.auth_gateway, name="login"),
    path("login/learner/", views.learner_login, name="learner_login"),
    path("login/trainer/", views.trainer_login, name="trainer_login"),
    path("login/admin/", views.admin_login, name="admin_login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("register/", views.register, name="register"),
    path("forgot-password/", views.forgot_password, name="forgot_password"),
    path("reset-password/verify/", views.reset_password_verify, name="reset_password_verify"),
    path("google/login/", views.google_login, name="google_login"),
    path("google/login/callback/", views.google_callback, name="google_callback"),
    path("profile/", views.profile, name="profile"),
    path("profile/edit/", views.profile_edit, name="profile_edit"),
    path("profile/password/", views.PasswordChangeView.as_view(), name="password_change"),
    path("people/<str:username>/", views.profile, name="person"),
    path("users/", views.user_list, name="users"),
    path("users/<oid:pk>/role/", views.user_set_role, name="set_role"),
]
