import csv
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import trainer_required
from accounts.models import User
from assessments.models import Attempt, Quiz
from courses.models import Category, Certificate, Course, Enrollment, LessonProgress, MentorNote
from courses.services import attach_course_stats, progress_map
from courses.views import _infer_role_track
from knowledge.models import Post

from .forms import AnnouncementForm
from .models import Announcement
from .services import badges_for, level_for, points_for


def home(request):
    if request.user.is_authenticated:
        if request.user.is_trainer:
            return redirect("core:dashboard")
        user = request.user
        enrollments = list(Enrollment.objects.filter(user=user).select_related("course", "course__category", "last_lesson"))
        enrolled_courses = attach_course_stats([e.course for e in enrollments], user)
        in_progress = [c for c in enrolled_courses if not c.my_enrollment.is_completed]
        completed_count = sum(1 for c in enrolled_courses if c.my_enrollment.is_completed)
        enrolled_ids = [c.pk for c in enrolled_courses]

        published_all = list(Course.objects.filter(status=Course.Status.PUBLISHED).select_related("category", "instructor"))
        cat_counts = Counter(c.category_id for c in published_all if c.category_id)
        categories = list(Category.objects.all())
        for cat in categories:
            cat.course_count = cat_counts.get(cat.pk, 0)

        track_label, priority_cats = _infer_role_track(user.designation, user.department, user.bio)
        priority_rank = {name: i for i, name in enumerate(priority_cats)}

        unseen = [c for c in published_all if c.pk not in enrolled_ids]
        unseen_stats = attach_course_stats(unseen, user)
        role_matches = [c for c in unseen_stats if c.category and c.category.name in priority_rank]
        if role_matches:
            recommended = sorted(
                unseen_stats,
                key=lambda c: (
                    priority_rank.get(c.category.name if c.category else "", 99),
                    not c.is_mandatory,
                    -c.num_enrolled,
                ),
            )[:3]
        else:
            recommended = sorted(unseen_stats, key=lambda c: (not c.is_mandatory, -c.num_enrolled))[:3]

        mandatory_pending = [c for c in in_progress if c.is_mandatory] + [c for c in unseen_stats if c.is_mandatory]
        points = points_for([user.pk])[user.pk]
        return render(request, "core/learner_home.html", {
            "in_progress": in_progress[:3],
            "recommended": recommended,
            "mandatory_pending": mandatory_pending,
            "categories": categories,
            "recent_posts": Post.objects.select_related("author")[:4],
            "points": points,
            "level": level_for(points),
            "role_track": track_label,
            "has_profile_match": bool(user.designation or user.department),
            "portal_totals": {
                "courses": len(published_all),
                "categories": len(categories),
                "assessments": Quiz.objects.filter(course_id__in=[c.pk for c in published_all]).count(),
                "posts": Post.objects.count(),
                "enrolled": len(enrolled_courses),
                "completed": completed_count,
                "certificates": Certificate.objects.filter(user=user).count(),
            },
            "hour": timezone.localtime().hour,
        })
    stats = {
        "courses": Course.objects.filter(status=Course.Status.PUBLISHED).count(),
        "learners": User.objects.count(),
        "certificates": Certificate.objects.count(),
        "posts": Post.objects.count(),
    }
    featured = attach_course_stats(Course.objects.filter(status=Course.Status.PUBLISHED).select_related("category")[:3])
    return render(request, "core/home.html", {"stats": stats, "featured": featured})


def _activity_series(user, days=14):
    today = timezone.localdate()
    start = today - timedelta(days=days - 1)
    counts = Counter(
        timezone.localtime(ts).date()
        for ts in LessonProgress.objects.filter(
            user=user, completed_at__gte=timezone.make_aware(datetime.combine(start, time.min))
        ).values_list("completed_at", flat=True)
    )
    labels = [(start + timedelta(days=i)) for i in range(days)]
    return [d.strftime("%d %b") for d in labels], [counts[d] for d in labels]


def _trainer_dashboard(request):
    """Dedicated Trainer & Admin command center scoped strictly to managed courses."""
    user = request.user
    scope_qs = Course.objects.all() if user.is_portal_admin else Course.objects.filter(instructor=user)
    my_courses = attach_course_stats(scope_qs.select_related("category"))
    ids = [c.pk for c in my_courses]

    enrollments = list(Enrollment.objects.filter(course_id__in=ids).values_list("course_id", "user_id", "completed_at"))
    comp_by_course = Counter(cid for cid, _, done in enrollments if done)

    quizzes = list(Quiz.objects.filter(course_id__in=ids))
    quizzes_by_course = defaultdict(list)
    for q in quizzes:
        quizzes_by_course[q.course_id].append(q)

    attempts = list(Attempt.objects.filter(quiz_id__in=[q.pk for q in quizzes]).select_related("user", "quiz"))
    scores = [a.score for a in attempts]
    pass_rate = round(sum(a.passed for a in attempts) * 100 / len(attempts)) if attempts else None

    for c in my_courses:
        c.num_completed = comp_by_course[c.pk]
        c.completion_rate = round(c.num_completed * 100 / c.num_enrolled) if c.num_enrolled else 0
        c.course_quizzes = quizzes_by_course[c.pk]
        c.primary_quiz = c.course_quizzes[0] if c.course_quizzes else None

    my_courses.sort(key=lambda c: (-c.num_enrolled, -c.created_at.timestamp()))

    # Identify learners needing mentor attention (failed quiz or <40% progress & incomplete)
    full_enrollments = list(Enrollment.objects.filter(course_id__in=ids, completed_at__isnull=True).select_related("user", "course"))
    course_by_id = {c.pk: c for c in my_courses}
    best_by_uc = {}
    failed_uc = set()
    for a in attempts:
        key = (a.user_id, a.quiz.course_id)
        best_by_uc[key] = max(best_by_uc.get(key, 0), a.score)
        if not a.passed:
            failed_uc.add(key)

    mentor_attention = []
    if full_enrollments:
        lesson_counts = defaultdict(int)
        from courses.models import Lesson
        for cid in Lesson.objects.filter(module__course_id__in=ids).values_list("module__course_id", flat=True):
            lesson_counts[cid] += 1
        prog_cache = {}
        for enr in full_enrollments:
            if enr.user_id not in prog_cache:
                prog_cache[enr.user_id] = progress_map(enr.user, [e.course_id for e in full_enrollments if e.user_id == enr.user_id])
            pct = prog_cache[enr.user_id].get(enr.course_id, 0)
            best_sc = best_by_uc.get((enr.user_id, enr.course_id))
            failed_quiz = (enr.user_id, enr.course_id) in failed_uc and (best_sc is None or best_sc < 60)
            if failed_quiz or pct < 40:
                mentor_attention.append({
                    "user": enr.user,
                    "course": course_by_id.get(enr.course_id, enr.course),
                    "progress": pct,
                    "best_score": best_sc,
                    "reason": "Quiz needs retake" if failed_quiz else ("Not started" if pct == 0 else "Low progress"),
                })
        mentor_attention.sort(key=lambda item: (item["best_score"] is not None, item["progress"]))

    recent_mentor_notes = list(
        MentorNote.objects.filter(course_id__in=ids).select_related("learner", "course", "recommended_quiz")[:6]
    )

    recent_notes = (
        Announcement.objects.select_related("author")[:5]
        if user.is_portal_admin
        else Announcement.objects.filter(author=user).select_related("author")[:5]
    )
    trainer_ctx = {
        "courses": len(my_courses),
        "published": sum(c.is_published for c in my_courses),
        "drafts": sum(not c.is_published for c in my_courses),
        "learners": len({uid for _, uid, _ in enrollments}),
        "enrollments": len(enrollments),
        "completion_rate": round(sum(1 for _, _, d in enrollments if d) * 100 / len(enrollments)) if enrollments else 0,
        "quiz_count": len(quizzes),
        "avg_score": round(sum(scores) / len(scores)) if scores else None,
        "pass_rate": pass_rate,
        "my_courses": my_courses,
        "recent_attempts": attempts[:8],
        "recent_announcements": recent_notes,
        "mentor_attention": mentor_attention[:6],
        "recent_mentor_notes": recent_mentor_notes,
    }
    return render(request, "core/trainer_dashboard.html", {
        "trainer": trainer_ctx,
        "hour": timezone.localtime().hour,
    })


@login_required
def dashboard(request):
    user = request.user
    if user.is_trainer:
        return _trainer_dashboard(request)
    enrollments = list(Enrollment.objects.filter(user=user).select_related("course", "course__category", "last_lesson"))
    courses = attach_course_stats([e.course for e in enrollments], user)
    in_progress = [c for c in courses if not c.my_enrollment.is_completed]
    completed = [c for c in courses if c.my_enrollment.is_completed]
    enrolled_ids = [c.pk for c in courses]

    recommended = Course.objects.filter(status=Course.Status.PUBLISHED).exclude(id__in=enrolled_ids).select_related("category")
    recommended = sorted(attach_course_stats(recommended), key=lambda c: (not c.is_mandatory, -c.num_enrolled))[:3]
    mandatory_pending = [c for c in in_progress if c.is_mandatory] + [c for c in recommended if c.is_mandatory]

    all_attempts = list(Attempt.objects.filter(user=user).select_related("quiz", "quiz__course"))
    attempts = all_attempts[:10]
    all_scores = [a.score for a in all_attempts]
    points = points_for([user.pk])[user.pk]
    labels, values = _activity_series(user)
    score_labels = [a.submitted_at.strftime("%d %b") for a in reversed(all_attempts[:10])]
    score_values = [round(a.score) for a in reversed(all_attempts[:10])]
    pass_rate = round(sum(a.passed for a in all_attempts) * 100 / len(all_attempts)) if all_attempts else None

    certificates = list(Certificate.objects.filter(user=user).select_related("course"))
    my_posts = list(Post.objects.filter(author=user)[:5])
    mentor_notes = list(
        MentorNote.objects.filter(learner=user)
        .select_related("trainer", "course", "recommended_lesson", "recommended_quiz")[:6]
    )

    badges = badges_for(user)
    passed_attempts = [a for a in all_attempts if a.passed]
    passed_count = len({a.quiz_id for a in passed_attempts})

    # Performance & areas needing improvement (quizzes failed / <80% + low-progress courses)
    quiz_perf = {}
    for a in all_attempts:
        cur = quiz_perf.get(a.quiz_id)
        if cur is None:
            quiz_perf[a.quiz_id] = {"quiz": a.quiz, "best": a.score, "passed": a.passed}
        else:
            cur["best"] = max(cur["best"], a.score)
            cur["passed"] = cur["passed"] or a.passed
    needs_improvement = sorted(
        [item for item in quiz_perf.values() if (not item["passed"]) or item["best"] < 80],
        key=lambda item: (item["passed"], item["best"]),
    )[:4]
    low_progress_courses = sorted(
        [c for c in in_progress if c.my_progress < 60],
        key=lambda c: c.my_progress,
    )[:3]

    # Personal achievements: overall leaderboard podium, 1st/2nd/3rd in assessments, and earned certificates
    personal_achievements = []
    if points > 0:
        all_points = points_for()
        active_ids = list(User.objects.filter(is_active=True).values_list("id", flat=True))
        ranked_ids = sorted(active_ids, key=lambda uid: all_points.get(uid, 0), reverse=True)
        if user.pk in ranked_ids:
            overall_rank = ranked_ids.index(user.pk) + 1
            if overall_rank <= 3:
                personal_achievements.append({
                    "title": f"Rank #{overall_rank} Overall",
                    "subtitle": "Portal Leaderboard",
                    "detail": f"{points} pts",
                    "icon": "crown" if overall_rank == 1 else "trophy",
                    "tone": {1: "gold", 2: "silver", 3: "bronze"}[overall_rank],
                    "url": "",
                })

    if passed_attempts:
        quiz_titles = {a.quiz_id: a.quiz.title for a in passed_attempts}
        quiz_best = defaultdict(dict)
        for qid, uid, score, ts in Attempt.objects.filter(
            quiz_id__in=list(quiz_titles), passed=True
        ).values_list("quiz_id", "user_id", "score", "submitted_at"):
            prev = quiz_best[qid].get(uid)
            if prev is None or score > prev[0] or (score == prev[0] and ts < prev[1]):
                quiz_best[qid][uid] = (score, ts)
        ordinals = {1: "1st", 2: "2nd", 3: "3rd"}
        tones = {1: "gold", 2: "silver", 3: "bronze"}
        for qid, title in quiz_titles.items():
            board = sorted(quiz_best[qid].items(), key=lambda item: (-item[1][0], item[1][1]))
            pos = next((i + 1 for i, (uid, _) in enumerate(board) if uid == user.pk), None)
            if pos in (1, 2, 3):
                my_score = quiz_best[qid][user.pk][0]
                personal_achievements.append({
                    "title": f"{ordinals[pos]} Place",
                    "subtitle": title,
                    "detail": f"{my_score:.0f}% score",
                    "icon": "trophy" if pos == 1 else "medal",
                    "tone": tones[pos],
                    "url": "",
                })

    for cert in certificates:
        personal_achievements.append({
            "title": "Certified",
            "subtitle": cert.course.title,
            "detail": cert.code,
            "icon": "award",
            "tone": "blue",
            "url": cert.get_absolute_url(),
        })

    context = {
        "in_progress": in_progress[:4],
        "completed_courses": completed,
        "certificates": certificates,
        "my_posts": my_posts,
        "mentor_notes": mentor_notes,
        "recommended": recommended,
        "mandatory_pending": mandatory_pending,
        "stats": {
            "enrolled": len(courses),
            "in_progress": len(in_progress),
            "completed": len(completed),
            "certificates": len(certificates),
            "avg_score": round(sum(all_scores) / len(all_scores)) if all_scores else 0,
            "lessons": LessonProgress.objects.filter(user=user).count(),
            "passed_quizzes": passed_count,
            "pass_rate": pass_rate,
        },
        "points": points,
        "level": level_for(points),
        "badges": badges,
        "personal_achievements": personal_achievements,
        "attempts": attempts,
        "needs_improvement": needs_improvement,
        "low_progress_courses": low_progress_courses,
        "activity_labels": labels,
        "activity_values": values,
        "score_labels": score_labels,
        "score_values": score_values,
        "hour": timezone.localtime().hour,
    }

    return render(request, "core/dashboard.html", context)


def _analytics_scope(user):
    courses = Course.objects.select_related("category", "instructor")
    if not user.is_portal_admin:
        courses = courses.filter(instructor=user)
    return list(courses)


@trainer_required
def analytics(request):
    courses = _analytics_scope(request.user)
    course_ids = [c.pk for c in courses]
    by_id = {c.pk: c for c in courses}
    enrollments = list(Enrollment.objects.filter(course_id__in=course_ids).select_related("user"))
    quizzes = list(Quiz.objects.filter(course_id__in=course_ids))
    attempts = list(Attempt.objects.filter(quiz_id__in=[q.pk for q in quizzes]).select_related("user"))

    # Course performance
    per_course = defaultdict(lambda: {"enrolled": 0, "completed": 0})
    for e in enrollments:
        per_course[e.course_id]["enrolled"] += 1
        per_course[e.course_id]["completed"] += e.is_completed
    top = sorted(courses, key=lambda c: per_course[c.pk]["enrolled"], reverse=True)[:8]

    # Department participation
    dept_learners, dept_completed = defaultdict(set), defaultdict(int)
    for e in enrollments:
        dept = e.user.department or "Unassigned"
        dept_learners[dept].add(e.user_id)
        dept_completed[dept] += e.is_completed
    departments = sorted(dept_learners, key=lambda d: len(dept_learners[d]), reverse=True)

    # Monthly enrolment trend (last 6 months)
    now = timezone.localtime()
    months = []
    for i in range(5, -1, -1):
        y, m = now.year, now.month - i
        while m <= 0:
            m += 12
            y -= 1
        months.append((y, m))
    month_enrol = Counter((timezone.localtime(e.enrolled_at).year, timezone.localtime(e.enrolled_at).month) for e in enrollments)
    month_done = Counter(
        (timezone.localtime(e.completed_at).year, timezone.localtime(e.completed_at).month) for e in enrollments if e.completed_at
    )

    # Assessment performance
    quiz_stats = []
    for q in quizzes:
        qa = [a for a in attempts if a.quiz_id == q.pk]
        if qa:
            quiz_stats.append({
                "quiz": q, "course": by_id[q.course_id], "attempts": len(qa),
                "avg": round(sum(a.score for a in qa) / len(qa)),
                "pass_rate": round(sum(a.passed for a in qa) * 100 / len(qa)),
            })

    # Category split
    cat_counts = Counter(by_id[e.course_id].category.name if by_id[e.course_id].category else "Other" for e in enrollments)
    cat_colors = {c.name: c.color for c in Category.objects.all()}

    # Top learners within scope
    learner_points = points_for(list({e.user_id for e in enrollments}))
    users = {e.user_id: e.user for e in enrollments}
    leaders = sorted(learner_points.items(), key=lambda kv: kv[1], reverse=True)[:5]

    completed_total = sum(e.is_completed for e in enrollments)
    context = {
        "summary": {
            "courses": len(courses),
            "learners": len(users),
            "enrollments": len(enrollments),
            "completion_rate": round(completed_total * 100 / len(enrollments)) if enrollments else 0,
            "avg_score": round(sum(a.score for a in attempts) / len(attempts)) if attempts else 0,
            "pass_rate": round(sum(a.passed for a in attempts) * 100 / len(attempts)) if attempts else 0,
            "certificates": Certificate.objects.filter(course_id__in=course_ids).count(),
            "total_users": User.objects.count(),
        },
        "course_chart": {
            "labels": [c.title[:28] + ("…" if len(c.title) > 28 else "") for c in top],
            "enrolled": [per_course[c.pk]["enrolled"] for c in top],
            "completed": [per_course[c.pk]["completed"] for c in top],
        },
        "dept_chart": {
            "labels": departments,
            "learners": [len(dept_learners[d]) for d in departments],
            "completed": [dept_completed[d] for d in departments],
        },
        "trend_chart": {
            "labels": [date(y, m, 1).strftime("%b %Y") for y, m in months],
            "enrolled": [month_enrol[k] for k in months],
            "completed": [month_done[k] for k in months],
        },
        "cat_chart": {
            "labels": list(cat_counts),
            "values": list(cat_counts.values()),
            "colors": [cat_colors.get(n, "#94a3b8") for n in cat_counts],
        },
        "quiz_stats": quiz_stats,
        "course_rows": [
            {"course": c, **per_course[c.pk],
             "rate": round(per_course[c.pk]["completed"] * 100 / per_course[c.pk]["enrolled"]) if per_course[c.pk]["enrolled"] else 0}
            for c in sorted(courses, key=lambda c: per_course[c.pk]["enrolled"], reverse=True)
        ],
        "leaders": [(users[uid], pts) for uid, pts in leaders],
    }
    return render(request, "core/analytics.html", context)


@trainer_required
def export_report(request):
    courses = _analytics_scope(request.user)
    enrollments = list(Enrollment.objects.filter(course_id__in=[c.pk for c in courses]).select_related("user", "course"))
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="capacity-connect-report-{timezone.localdate()}.csv"'
    writer = csv.writer(response)
    writer.writerow(["Employee ID", "Name", "Username", "Department", "Course", "Enrolled on", "Progress %", "Best score %", "Completed on"])
    best = {}
    for uid, qid, score in Attempt.objects.values_list("user_id", "quiz__course_id", "score"):
        best[(uid, qid)] = max(best.get((uid, qid), 0), score)
    progress_cache = {}
    for e in enrollments:
        if e.user_id not in progress_cache:
            progress_cache[e.user_id] = progress_map(e.user, [c.pk for c in courses])
        writer.writerow([
            e.user.employee_id, e.user.display_name, e.user.username, e.user.department, e.course.title,
            timezone.localtime(e.enrolled_at).strftime("%Y-%m-%d"),
            progress_cache[e.user_id].get(e.course_id, 0),
            best.get((e.user_id, e.course_id), ""),
            timezone.localtime(e.completed_at).strftime("%Y-%m-%d") if e.completed_at else "",
        ])
    return response


@login_required
def leaderboard(request):
    dept = request.GET.get("department", "")
    users = User.objects.filter(is_active=True)
    if dept:
        users = users.filter(department=dept)
    users = list(users)
    points = points_for([u.pk for u in users])
    certs = Counter(Certificate.objects.values_list("user_id", flat=True))
    for u in users:
        u.points = points[u.pk]
        u.level = level_for(u.points)
        u.num_certificates = certs[u.pk]
    ranked = sorted(users, key=lambda u: u.points, reverse=True)
    my_rank = next((i + 1 for i, u in enumerate(ranked) if u.pk == request.user.pk), None)
    departments = sorted({d for d in User.objects.values_list("department", flat=True) if d})
    return render(request, "core/leaderboard.html", {
        "podium": ranked[:3], "rest": ranked[3:25], "my_rank": my_rank,
        "department": dept, "departments": departments,
    })


def _serialize_announcement(a, user):
    return {
        "id": str(a.pk),
        "title": a.title,
        "body": a.body,
        "priority": a.priority,
        "priority_label": a.get_priority_display(),
        "author_name": a.author.display_name if a.author else "Training Team",
        "author_initials": a.author.initials if a.author else "TT",
        "author_color": a.author.avatar_color if a.author else "#2563eb",
        "created_display": timezone.localtime(a.created_at).strftime("%d %b %Y, %H:%M"),
        "created_ts": int(a.created_at.timestamp()),
        "can_delete": bool(user.is_portal_admin or a.author_id == user.pk),
        "delete_url": f"/announcements/{a.pk}/delete/",
    }


@login_required
def announcements_feed(request):
    """JSON feed of portal-wide notifications for the right-side drawer."""
    notes = list(Announcement.objects.select_related("author")[:25])
    return JsonResponse({
        "notifications": [_serialize_announcement(a, request.user) for a in notes],
        "count": len(notes),
        "latest_ts": int(notes[0].created_at.timestamp()) if notes else 0,
    })


@login_required
def announcements(request):
    form = AnnouncementForm(request.POST or None)
    is_fetch = request.headers.get("x-requested-with") == "fetch"
    if request.method == "POST":
        if not request.user.is_trainer:
            if is_fetch:
                return JsonResponse({"error": "Only trainers or administrators can broadcast notifications."}, status=403)
            return redirect("core:announcements")
        if form.is_valid():
            obj = form.save(commit=False)
            obj.author = request.user
            obj.save()
            if is_fetch:
                return JsonResponse({"ok": True, "notification": _serialize_announcement(obj, request.user)})
            messages.success(request, "Notification sent to all users.")
            return redirect(request.META.get("HTTP_REFERER") or "core:announcements")
        if is_fetch:
            return JsonResponse({"error": "Please provide both title and message."}, status=400)
    return render(request, "core/announcements.html", {
        "announcements": Announcement.objects.select_related("author"),
        "form": form,
    })


@trainer_required
@require_POST
def announcement_delete(request, pk):
    obj = get_object_or_404(Announcement, pk=pk)
    is_fetch = request.headers.get("x-requested-with") == "fetch"
    if obj.author_id == request.user.pk or request.user.is_portal_admin:
        obj.delete()
        if is_fetch:
            return JsonResponse({"ok": True})
        messages.success(request, "Notification removed.")
    elif is_fetch:
        return JsonResponse({"error": "Permission denied."}, status=403)
    return redirect(request.META.get("HTTP_REFERER") or "core:announcements")


@login_required
def search(request):
    q = request.GET.get("q", "").strip()
    courses, posts, people = [], [], []
    if q:
        courses = attach_course_stats(
            Course.objects.filter(status=Course.Status.PUBLISHED)
            .filter(Q(title__icontains=q) | Q(summary__icontains=q) | Q(description__icontains=q))
            .select_related("category")[:12],
            request.user,
        )
        posts = Post.objects.filter(Q(title__icontains=q) | Q(body__icontains=q) | Q(tags__icontains=q)).select_related("author")[:10]
        people = User.objects.filter(
            Q(first_name__icontains=q) | Q(last_name__icontains=q) | Q(username__icontains=q) | Q(department__icontains=q)
        )[:8]
    return render(request, "core/search.html", {"q": q, "courses": courses, "posts": posts, "people": people})
