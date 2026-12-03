import json
from collections import defaultdict

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import can_manage_course, trainer_required
from accounts.models import User
from assessments.models import Attempt, Quiz
from core.ai import generate_gemini_reply
from core.services import level_for, points_for
from knowledge.models import Comment, Post

from .forms import CourseForm, LessonForm, MentorNoteForm, ModuleForm, ReviewForm
from .models import Category, Certificate, Competency, Course, Enrollment, Lesson, LessonProgress, MentorNote, Module, Review
from .services import attach_course_stats, check_course_completion, course_progress, passed_quiz_ids, progress_map


def _managed_course(request, slug):
    course = get_object_or_404(Course, slug=slug)
    if not can_manage_course(request.user, course):
        raise PermissionDenied
    return course


# ---------------------------------------------------------------- learners

@login_required
def catalog(request):
    courses = Course.objects.filter(status=Course.Status.PUBLISHED).select_related("category", "instructor")
    q = request.GET.get("q", "").strip()
    category = request.GET.get("category", "")
    level = request.GET.get("level", "")
    sort = request.GET.get("sort", "newest")
    if q:
        courses = courses.filter(Q(title__icontains=q) | Q(summary__icontains=q) | Q(description__icontains=q))
    if category:
        courses = courses.filter(category__slug=category)
    if level:
        courses = courses.filter(level=level)
    if request.GET.get("mandatory"):
        courses = courses.filter(is_mandatory=True)
    courses = attach_course_stats(courses, request.user)
    if sort == "popular":
        courses.sort(key=lambda c: c.num_enrolled, reverse=True)
    elif sort == "rating":
        courses.sort(key=lambda c: c.rating, reverse=True)
    elif sort == "title":
        courses.sort(key=lambda c: c.title.lower())
    paginator = Paginator(courses, 24)
    page_obj = paginator.get_page(request.GET.get("page"))
    return render(request, "courses/catalog.html", {
        "courses": page_obj,
        "page_obj": page_obj,
        "total_count": paginator.count,
        "categories": Category.objects.all(),
        "levels": Course.Level.choices,
        "q": q, "category": category, "level": level, "sort": sort,
        "mandatory": request.GET.get("mandatory", ""),
    })


@login_required
def course_detail(request, slug):
    course = get_object_or_404(Course.objects.select_related("category", "instructor"), slug=slug)
    manager = can_manage_course(request.user, course)
    if not course.is_published and not manager:
        raise Http404
    attach_course_stats([course], request.user)
    modules = list(course.modules.prefetch_related("lessons"))
    done = set(
        LessonProgress.objects.filter(user=request.user, lesson__module__course=course).values_list("lesson_id", flat=True)
    )
    for m in modules:
        m.lesson_list = list(m.lessons.all())
        for lesson in m.lesson_list:
            lesson.done = lesson.pk in done
    quizzes = list(course.quizzes.all())
    passed = passed_quiz_ids(request.user, [q.pk for q in quizzes])
    for quiz in quizzes:
        quiz.passed = quiz.pk in passed
        quiz.num_questions = quiz.questions.count()
    my_review = Review.objects.filter(course=course, user=request.user).first()
    certificate = Certificate.objects.filter(course=course, user=request.user).first()
    total_minutes = sum(lesson.duration_minutes for m in modules for lesson in m.lesson_list)
    mentor_notes = list(
        MentorNote.objects.filter(course=course, learner=request.user).select_related(
            "trainer", "recommended_lesson", "recommended_quiz"
        )
    )
    return render(request, "courses/detail.html", {
        "course": course,
        "modules": modules,
        "quizzes": quizzes,
        "reviews": course.reviews.select_related("user")[:10],
        "review_form": ReviewForm(instance=my_review),
        "my_review": my_review,
        "certificate": certificate,
        "is_manager": manager,
        "total_minutes": total_minutes,
        "competencies": course.competencies.all(),
        "mentor_notes": mentor_notes,
    })


@login_required
@require_POST
def enroll(request, slug):
    course = get_object_or_404(Course, slug=slug, status=Course.Status.PUBLISHED)
    _, created = Enrollment.objects.get_or_create(user=request.user, course=course)
    if created:
        messages.success(request, f"You're enrolled in “{course.title}”. Let's begin!")
    return redirect("courses:learn", slug=slug)


@login_required
def learn(request, slug, lesson_id=None):
    course = get_object_or_404(Course, slug=slug)
    enrollment = Enrollment.objects.filter(user=request.user, course=course).first()
    if not enrollment and not can_manage_course(request.user, course):
        messages.info(request, "Enroll in this course to start learning.")
        return redirect(course)
    modules = list(course.modules.prefetch_related("lessons"))
    lessons = [lesson for m in modules for lesson in m.lessons.all()]
    if not lessons:
        messages.info(request, "This course has no lessons yet.")
        return redirect(course)
    done = set(
        LessonProgress.objects.filter(user=request.user, lesson_id__in=[l.pk for l in lessons]).values_list("lesson_id", flat=True)
    )
    if lesson_id:
        lesson = next((l for l in lessons if str(l.pk) == lesson_id), None)
        if lesson is None:
            raise Http404
    else:
        resume = enrollment.last_lesson if enrollment else None
        lesson = next((l for l in lessons if l.pk not in done), None) or (resume or lessons[0])
    idx = next(i for i, l in enumerate(lessons) if l.pk == lesson.pk)
    for m in modules:
        m.lesson_list = list(m.lessons.all())
        for l in m.lesson_list:
            l.done = l.pk in done
    if enrollment and enrollment.last_lesson_id != lesson.pk:
        enrollment.last_lesson = lesson
        enrollment.save(update_fields=["last_lesson"])
    quizzes = list(course.quizzes.all())
    passed = passed_quiz_ids(request.user, [q.pk for q in quizzes])
    for quiz in quizzes:
        quiz.passed = quiz.pk in passed
    mentor_notes = list(
        MentorNote.objects.filter(course=course, learner=request.user).select_related(
            "trainer", "recommended_lesson", "recommended_quiz"
        )[:3]
    )
    return render(request, "courses/learn.html", {
        "course": course,
        "modules": modules,
        "lesson": lesson,
        "is_done": lesson.pk in done,
        "prev_lesson": lessons[idx - 1] if idx > 0 else None,
        "next_lesson": lessons[idx + 1] if idx + 1 < len(lessons) else None,
        "progress": progress_map(request.user, [course.pk])[course.pk],
        "position": idx + 1,
        "total": len(lessons),
        "quizzes": quizzes,
        "enrollment": enrollment,
        "mentor_notes": mentor_notes,
    })


@login_required
@require_POST
def complete_lesson(request, lesson_id):
    lesson = get_object_or_404(Lesson.objects.select_related("module__course"), pk=lesson_id)
    course = lesson.module.course
    if not Enrollment.objects.filter(user=request.user, course=course).exists():
        raise PermissionDenied
    LessonProgress.objects.get_or_create(user=request.user, lesson=lesson)
    certificate = check_course_completion(request.user, course)
    if certificate:
        messages.success(request, f"🎉 Congratulations! You completed “{course.title}” and earned a certificate.")
        return redirect(certificate)
    next_id = request.POST.get("next")
    if next_id:
        return redirect("courses:learn_lesson", slug=course.slug, lesson_id=next_id)
    lesson_ids = set(course.lessons().values_list("id", flat=True))
    done_ids = set(LessonProgress.objects.filter(user=request.user, lesson_id__in=list(lesson_ids)).values_list("lesson_id", flat=True))
    if lesson_ids - done_ids:
        return redirect("courses:learn", slug=course.slug)
    passed = passed_quiz_ids(request.user)
    remaining = [q for q in course.quizzes.all() if q.pk not in passed]
    if remaining:
        messages.info(request, "All lessons done! Pass the assessment to complete the course.")
        return redirect(remaining[0])
    return redirect("courses:learn_lesson", slug=course.slug, lesson_id=lesson.pk)


@login_required
@require_POST
def review(request, slug):
    course = get_object_or_404(Course, slug=slug)
    if not Enrollment.objects.filter(user=request.user, course=course).exists():
        raise PermissionDenied
    instance = Review.objects.filter(course=course, user=request.user).first()
    form = ReviewForm(request.POST, instance=instance)
    if form.is_valid():
        obj = form.save(commit=False)
        obj.course, obj.user = course, request.user
        obj.save()
        messages.success(request, "Thanks for your feedback!")
    return redirect(course.get_absolute_url() + "#reviews")


@login_required
def my_learning(request):
    enrollments = list(Enrollment.objects.filter(user=request.user).select_related("course", "course__category", "last_lesson"))
    courses = attach_course_stats([e.course for e in enrollments], request.user)
    return render(request, "courses/my_learning.html", {
        "in_progress": [c for c in courses if not c.my_enrollment.is_completed],
        "completed": [c for c in courses if c.my_enrollment.is_completed],
    })


@login_required
def my_certificates(request):
    return render(request, "courses/certificates.html", {
        "certificates": Certificate.objects.filter(user=request.user).select_related("course", "course__category"),
    })


def certificate(request, code):
    """Public, printable certificate page — doubles as a verification link."""
    cert = get_object_or_404(Certificate.objects.select_related("user", "course", "course__instructor"), code=code.upper())
    return render(request, "courses/certificate.html", {"cert": cert})


def verify_certificate(request):
    code = request.GET.get("code", "").strip().upper()
    cert = Certificate.objects.filter(code=code).select_related("user", "course").first() if code else None
    return render(request, "courses/verify.html", {"code": code, "cert": cert, "searched": bool(code)})


def _build_competency_context(user):
    """Compute per-competency proficiency, next recommended courses, and practice quizzes."""
    comps = list(Competency.objects.all())
    links = defaultdict(set)
    published = list(Course.objects.filter(status=Course.Status.PUBLISHED).select_related("category"))
    published_ids = [c.pk for c in published]
    courses_by_id = {c.pk: c for c in published}

    through = Course.competencies.through.objects.filter(course_id__in=published_ids)
    for course_id, comp_id in through.values_list("course_id", "competency_id"):
        links[comp_id].add(course_id)

    completed_ids = set(
        Enrollment.objects.filter(user=user, completed_at__isnull=False).values_list("course_id", flat=True)
    )
    enrolled_ids = set(Enrollment.objects.filter(user=user).values_list("course_id", flat=True))
    progress = progress_map(user, published_ids)

    quizzes = list(Quiz.objects.filter(course_id__in=published_ids).select_related("course"))
    attempts = list(Attempt.objects.filter(user=user, quiz_id__in=[q.pk for q in quizzes]))
    best_by_quiz = {}
    passed_quiz = set()
    for a in attempts:
        best_by_quiz[a.quiz_id] = max(best_by_quiz.get(a.quiz_id, 0), a.score)
        if a.passed:
            passed_quiz.add(a.quiz_id)

    quizzes_by_course = defaultdict(list)
    for q in quizzes:
        q.user_best = best_by_quiz.get(q.pk)
        q.user_passed = q.pk in passed_quiz
        quizzes_by_course[q.course_id].append(q)

    for c in published:
        c.user_progress = progress.get(c.pk, 0)
        c.user_enrolled = c.pk in enrolled_ids
        c.user_completed = c.pk in completed_ids

    areas = defaultdict(list)
    for comp in comps:
        ids = links[comp.pk]
        comp.course_list = sorted(
            [courses_by_id[i] for i in ids if i in courses_by_id],
            key=lambda c: (c.user_completed, -c.user_progress, not c.is_mandatory, c.title),
        )
        comp.score = round(sum(progress.get(i, 0) for i in ids) / len(ids)) if ids else 0
        comp.completed = len(ids & completed_ids)
        comp.total = len(ids)
        comp.level = (
            "Expert" if comp.score >= 90 else "Proficient" if comp.score >= 60
            else "Developing" if comp.score >= 25 else "Awareness" if comp.score > 0 else "Not started"
        )
        comp.next_course = next((c for c in comp.course_list if not c.user_completed), None)
        comp_quizzes = [q for c in comp.course_list for q in quizzes_by_course[c.pk]]
        comp.quiz_list = comp_quizzes
        comp.next_quiz = next((q for q in comp_quizzes if not q.user_passed), comp_quizzes[0] if comp_quizzes else None)
        areas[comp.area].append(comp)

    avg_score = round(sum(c.score for c in comps) / len(comps)) if comps else 0
    proficient_count = sum(1 for c in comps if c.score >= 60)
    strongest = max(comps, key=lambda c: c.score) if comps and any(c.score > 0 for c in comps) else None
    focus_priority = sorted(
        [c for c in comps if c.score < 90 and c.course_list],
        key=lambda c: (c.score, -len(c.course_list), c.name),
    )
    return {
        "comps": comps,
        "areas": dict(areas),
        "published": published,
        "quizzes": quizzes,
        "avg_score": avg_score,
        "proficient_count": proficient_count,
        "strongest": strongest,
        "top_recommendations": focus_priority[:3],
        "chart_labels": [c.name for c in comps],
        "chart_values": [c.score for c in comps],
    }


@login_required
def competencies(request):
    """Competency framework with actionable course/practice paths and AI Skill Advisor."""
    ctx = _build_competency_context(request.user)
    ctx["ai_enabled"] = bool(settings.GEMINI_API_KEY)
    return render(request, "courses/competencies.html", ctx)


def _infer_role_track(designation, department, bio=""):
    """Map profile designation/department/bio keywords (e.g. FSD, SDE) to focus tracks."""
    text = f"{designation} {department} {bio}".lower()
    tracks = [
        (("fsd", "full stack", "fullstack", "web dev", "mern", "mean", "frontend", "react", "django"),
         "Full Stack Web Engineering", ["Full Stack & Web", "Software Engineering", "Cloud & DevOps", "AI & Machine Learning", "Design & Product"]),
        (("sde", "software engineer", "software dev", "backend", "dsa", "programmer", "coder", "research & development"),
         "Software Development Engineering (SDE)", ["Software Engineering", "Full Stack & Web", "Cloud & DevOps", "AI & Machine Learning"]),
        (("devops", "cloud", "sre", "infra", "docker", "kubernetes", "cyber", "security"),
         "Cloud, DevOps & Security", ["Cloud & DevOps", "Software Engineering", "Compliance & Ethics"]),
        (("ai", "ml", "machine learning", "data scien", "data analy", "analyst"),
         "AI, Machine Learning & Data", ["AI & Machine Learning", "Data & Analytics", "Software Engineering"]),
        (("qa", "test", "automation", "quality"),
         "Quality Assurance & Testing", ["Software Engineering", "Full Stack & Web", "Digital Skills"]),
        (("ui", "ux", "design", "product"),
         "UI/UX & Product Design", ["Design & Product", "Full Stack & Web", "Project Management", "Communication"]),
        (("finance", "account", "audit"),
         "Finance & Business Operations", ["Finance & Operations", "Data & Analytics", "Compliance & Ethics"]),
        (("hr", "human resource", "talent", "recruit", "people"),
         "Human Resources & People Ops", ["Human Resources", "Communication", "Leadership & Management", "Compliance & Ethics"]),
        (("sales", "marketing", "manager", "lead", "operations", "project"),
         "Leadership, Operations & Delivery", ["Project Management", "Leadership & Management", "Communication", "Data & Analytics", "Finance & Operations"]),
    ]
    matched_labels, priority_cats = [], []
    for keywords, label, cats in tracks:
        if any(kw in text for kw in keywords):
            matched_labels.append(label)
            for cat in cats:
                if cat not in priority_cats:
                    priority_cats.append(cat)
    if not matched_labels:
        return "General Professional Development", ["Digital Skills", "Communication", "Data & Analytics", "Compliance & Ethics"]
    return ", ".join(matched_labels), priority_cats


def _build_ai_grounding_context(user, ctx):
    """Build complete, zero-hallucination snapshot of profile, role track, progress, assessments & catalog."""
    published = ctx["published"]
    published_ids = [c.pk for c in published]

    # Points, level & overall rank
    all_points = points_for()
    my_points = all_points.get(user.pk, 0)
    my_level = level_for(my_points)
    active_ids = list(User.objects.filter(is_active=True).values_list("id", flat=True))
    ranked_ids = sorted(active_ids, key=lambda uid: all_points.get(uid, 0), reverse=True)
    my_rank = (ranked_ids.index(user.pk) + 1) if user.pk in ranked_ids else len(ranked_ids)

    # Lesson-level progress
    enrollments = {e.course_id: e for e in Enrollment.objects.filter(user=user, course_id__in=published_ids).select_related("last_lesson")}
    lessons = list(Lesson.objects.filter(module__course_id__in=published_ids).select_related("module").order_by("module__order", "order"))
    done_lesson_ids = set(LessonProgress.objects.filter(user=user).values_list("lesson_id", flat=True))
    lessons_by_course = defaultdict(list)
    for l in lessons:
        lessons_by_course[l.module.course_id].append(l)

    enrolled_lines, mandatory_pending = [], []
    for cr in published:
        c_lessons = lessons_by_course[cr.pk]
        done_count = sum(1 for l in c_lessons if l.pk in done_lesson_ids)
        if cr.is_mandatory and not cr.user_completed:
            mandatory_pending.append(f"{cr.title} ({cr.user_progress}% done, URL: {cr.get_absolute_url()})")
        if cr.pk in enrollments:
            enr = enrollments[cr.pk]
            next_lessons = [l.title for l in c_lessons if l.pk not in done_lesson_ids][:3]
            status_word = "Completed" if cr.user_completed else f"In progress ({cr.user_progress}%)"
            last_txt = enr.last_lesson.title if enr.last_lesson else "Not opened a lesson yet"
            enrolled_lines.append(
                f"- {cr.title} [{cr.category.name if cr.category else 'General'}]: {status_word} | Lessons: {done_count}/{len(c_lessons)} | Last lesson: {last_txt} | Next lessons: {', '.join(next_lessons) or 'All lessons done'}"
            )

    # Attempts & performance gaps
    attempts = list(Attempt.objects.filter(user=user).select_related("quiz", "quiz__course")[:15])
    attempt_lines = [
        f"- {a.quiz.title} ({a.quiz.course.title}): {a.score:.0f}% ({'Passed' if a.passed else 'Failed'}, {a.correct_count}/{a.total_questions} correct, on {a.submitted_at.strftime('%d %b %Y')})"
        for a in attempts
    ]
    weak_quizzes = [
        f"{q.title} (Best: {q.user_best:.0f}%, Pass mark: {q.pass_mark}%, URL: {q.get_absolute_url()})"
        for q in ctx["quizzes"] if q.user_best is not None and (not q.user_passed or q.user_best < 80)
    ]

    # Certificates & Knowledge Hub
    certs = list(Certificate.objects.filter(user=user).select_related("course"))
    cert_lines = [f"- {cert.course.title} (Code: {cert.code}, Issued: {cert.issued_at.strftime('%d %b %Y')}, URL: {cert.get_absolute_url()})" for cert in certs]
    posts_count = Post.objects.filter(author=user).count()
    comments_count = Comment.objects.filter(author=user).count()

    # Role track alignment
    track_label, priority_cats = _infer_role_track(user.designation, user.department, user.bio)

    comp_lines = [
        f"- {c.name} [{c.area}] | Score: {c.score}% ({c.level}) | Courses: {', '.join(cr.title for cr in c.course_list) or 'None'}"
        for c in ctx["comps"]
    ]
    course_lines = [
        f"- {cr.title} | {cr.category.name if cr.category else 'General'} | {cr.get_level_display()} | {cr.duration_hours}h{' | MANDATORY' if cr.is_mandatory else ''} | {'Completed' if cr.user_completed else (f'{cr.user_progress}% done' if cr.user_enrolled else 'Not enrolled')} | {cr.get_absolute_url()}"
        for cr in published
    ]
    quiz_lines = [
        f"- {q.title} | Course: {q.course.title} | Pass {q.pass_mark}% | {'Passed ' + str(round(q.user_best or 0)) + '%' if q.user_passed else (f'Best {q.user_best:.0f}%' if q.user_best is not None else 'Not attempted')} | {q.get_absolute_url()}"
        for q in ctx["quizzes"]
    ]

    next_lvl = f"{my_level['to_next']} pts to reach {my_level['next_name']}" if my_level["next_name"] else "Top level reached"
    return (
        f"USER PROFILE & ROLE:\n"
        f"- Name: {user.display_name} (Username: {user.username}, Employee ID: {user.employee_id or 'Not set'})\n"
        f"- Portal Role: {user.get_role_display()}\n"
        f"- Department: {user.department or 'Not set'}\n"
        f"- Designation: {user.designation or 'Not set'}\n"
        f"- Bio / Interests: {user.bio or 'Not set'}\n"
        f"- Detected Career Track from Profile: {track_label}\n"
        f"- Priority Categories for this Profile: {', '.join(priority_cats)}\n\n"
        f"USER OVERALL PROGRESS & STANDING:\n"
        f"- Total Points: {my_points} pts | Level: {my_level['name']} ({next_lvl}) | Leaderboard Rank: #{my_rank} of {len(active_ids)}\n"
        f"- Lessons Completed Total: {len(done_lesson_ids)} | Enrolled Courses: {len(enrollments)} | Completed Courses: {sum(1 for cr in published if cr.user_completed)} | Certificates: {len(certs)}\n"
        f"- Overall Skill Score: {ctx['avg_score']}% ({ctx['proficient_count']}/{len(ctx['comps'])} competencies at 60%+)\n"
        f"- Knowledge Hub Activity: {posts_count} posts, {comments_count} comments\n"
        f"- Mandatory Training Pending: {', '.join(mandatory_pending) or 'None — all caught up!'}\n\n"
        f"ENROLLED COURSES & LESSON PROGRESS:\n" + ("\n".join(enrolled_lines) or "Not enrolled in any course yet.") + "\n\n"
        f"RECENT ASSESSMENT ATTEMPTS:\n" + ("\n".join(attempt_lines) or "No assessment attempts yet.") + "\n\n"
        f"ASSESSMENTS NEEDING IMPROVEMENT (<80% or Failed):\n" + (", ".join(weak_quizzes) or "None") + "\n\n"
        f"EARNED CERTIFICATES:\n" + ("\n".join(cert_lines) or "No certificates earned yet.") + "\n\n"
        f"COMPETENCY SCORES:\n" + ("\n".join(comp_lines) or "None") + "\n\n"
        f"ALL PUBLISHED COURSES IN CATALOG (recommend strongest matches for Designation/Department/Bio first):\n" + ("\n".join(course_lines) or "None") + "\n\n"
        f"ALL ASSESSMENTS / QUIZZES:\n" + ("\n".join(quiz_lines) or "None") + "\n\n"
        f"PORTAL NAVIGATION PAGES:\n"
        f"- Courses Catalog: /courses/\n"
        f"- My Learning: /courses/my-learning/\n"
        f"- Assessments Portal: /assessments/\n"
        f"- Knowledge Hub: /knowledge/\n"
        f"- Dashboard: /dashboard/\n"
        f"- Certificates: /courses/certificates/\n"
        f"- Edit Profile (update Designation/Department/Bio): /accounts/profile/edit/"
    )


@login_required
@require_POST
def competency_ai_advisor(request):
    """Grounded Gemini AI advisor strictly scoped to user profile, progress, courses & tests."""
    if not settings.GEMINI_API_KEY:
        return JsonResponse({"error": "Gemini API key is not configured in .env."}, status=503)

    try:
        payload = json.loads(request.body.decode("utf-8")) if request.body else {}
    except json.JSONDecodeError:
        payload = {}
    question = (payload.get("question") or request.POST.get("question") or "").strip()
    if not question:
        return JsonResponse({"error": "Please enter your skill or learning question."}, status=400)
    if len(question) > 600:
        return JsonResponse({"error": "Please keep your question under 600 characters."}, status=400)

    ctx = _build_competency_context(request.user)
    grounding_context = _build_ai_grounding_context(request.user, ctx)

    system_prompt = (
        "You are Capacity Connect's personalized AI Learning & Career Assistant. Follow these rules STRICTLY:\n"
        "1. PROFILE & ROLE-DRIVEN RECOMMENDATIONS: Always look at the user's Designation, Department, Bio, and Detected Career Track FIRST (for example, Full Stack Developer / FSD, SDE / Software Engineer, DevOps, Data/AI, QA, UI/UX, HR, Finance, Sales/Ops). Prioritize the courses and assessments from the catalog that directly match what they should learn for their role — while keeping all catalog courses available if they ask about another field.\n"
        "2. COMPLETE PROGRESS AWARENESS: Use the exact numbers from their profile (points, level, leaderboard rank, completed vs remaining lessons, exact course progress %, quiz attempt scores, pass marks, certificates, and pending mandatory courses). Never guess or round inaccurately.\n"
        "3. ZERO HALLUCINATION: ONLY mention courses, quizzes, lessons, certificates, scores, and URLs that explicitly appear in PORTAL DATA CONTEXT. Never invent fake courses, external websites, tools, or scores.\n"
        "4. STRICT OUT-OF-SCOPE GUARD: If the question is unrelated to Capacity Connect, their career/role skills, learning roadmap, courses, assessments, certificates, or portal progress (for example: movies, sports/cricket, weather, politics, jokes, general trivia, or unrelated personal topics), politely decline and explain that you only answer questions about their Capacity Connect learning, skills, courses, and progress.\n"
        "5. RESPONSE STRUCTURE & CLICKABLE LINKS: Format cleanly using short section headings (### ...), concise bullet points (- ...), and bold highlights (**...**). Always format courses, quizzes, and portal pages as Markdown links with readable titles — e.g. [Full Stack Web Development Mastery](/courses/full-stack-web-development-mastery/). Never put a raw path as link text and never paste bare URLs outside links.\n"
        "6. LANGUAGE: Match the user's language naturally; default to clear, simple English."
    )

    contents = [
        {
            "role": "user",
            "parts": [{"text": f"PORTAL DATA CONTEXT (authoritative snapshot for this logged-in user):\n{grounding_context}"}],
        },
        {
            "role": "model",
            "parts": [{"text": "Understood. I have the user's complete profile, role track, progress, assessments, certificates, and full course catalog. I will stay strictly grounded and format links cleanly."}],
        },
    ]

    raw_history = payload.get("history")
    if isinstance(raw_history, list):
        for turn in raw_history[-6:]:
            if not isinstance(turn, dict):
                continue
            role = turn.get("role")
            text = (turn.get("text") or "").strip()
            if role in ("user", "model") and text:
                contents.append({"role": role, "parts": [{"text": text[:1200]}]})

    contents.append({"role": "user", "parts": [{"text": question}]})

    reply, error = generate_gemini_reply(contents, system_instruction=system_prompt, temperature=0.2, max_output_tokens=2048)
    if reply:
        return JsonResponse({"reply": reply})
    return JsonResponse({"error": error}, status=502)


@trainer_required
@require_POST
def course_ai_outline(request, slug):
    """Gemini AI helper for Trainers: draft a course module/lesson outline or lesson notes."""
    course = _managed_course(request, slug)
    try:
        payload = json.loads(request.body.decode("utf-8")) if request.body else {}
    except json.JSONDecodeError:
        payload = {}
    mode = (payload.get("mode") or "outline").strip()
    topic = (payload.get("topic") or "").strip()

    if mode == "lesson":
        lesson_title = topic or "Lesson Overview"
        prompt = (
            f"Course: {course.title} ({course.get_level_display()}, {course.category.name if course.category else 'General'})\n"
            f"Course summary: {course.summary}\n"
            f"Write concise, practical Markdown lesson notes for lesson titled: '{lesson_title}'.\n"
            f"Use `## Heading`, bullet lists `- ...`, `**bold**` key terms, inline `code` if technical, and end with `> Key takeaway: ...`."
        )
    else:
        focus = f"\nFocus area: {topic}" if topic else ""
        prompt = (
            f"Course: {course.title} ({course.get_level_display()}, {course.duration_hours}h, {course.category.name if course.category else 'General'})\n"
            f"Summary: {course.summary}{focus}\n\n"
            f"Suggest a practical 3-module course outline with 2-3 lessons per module, estimated minutes per lesson, and one-line objective per lesson."
        )

    reply, error = generate_gemini_reply(
        prompt,
        system_instruction="You are an expert corporate instructional designer creating crisp, practical training curricula.",
        temperature=0.35,
        max_output_tokens=1400,
    )
    if reply:
        return JsonResponse({"draft": reply})
    return JsonResponse({"error": error}, status=502)


# ---------------------------------------------------------------- trainers

@trainer_required
def studio(request):
    courses = Course.objects.select_related("category")
    if not request.user.is_portal_admin:
        courses = courses.filter(instructor=request.user)
    courses = attach_course_stats(courses)
    completions = defaultdict(int)
    for cid in Enrollment.objects.filter(course_id__in=[c.pk for c in courses], completed_at__isnull=False).values_list("course_id", flat=True):
        completions[cid] += 1
    for c in courses:
        c.num_completed = completions[c.pk]
        c.completion_rate = round(c.num_completed * 100 / c.num_enrolled) if c.num_enrolled else 0
    return render(request, "courses/studio.html", {"courses": courses})


@trainer_required
def course_create(request):
    form = CourseForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        course = form.save(commit=False)
        course.instructor = request.user
        course.save()
        form.save_m2m()
        messages.success(request, "Course created. Now add modules and lessons.")
        return redirect("courses:manage", slug=course.slug)
    return render(request, "courses/course_form.html", {"form": form})


@trainer_required
def course_edit(request, slug):
    course = _managed_course(request, slug)
    form = CourseForm(request.POST or None, instance=course)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Course details saved.")
        return redirect("courses:manage", slug=course.slug)
    return render(request, "courses/course_form.html", {"form": form, "course": course})


@trainer_required
@require_POST
def course_delete(request, slug):
    course = _managed_course(request, slug)
    course.delete()
    messages.success(request, f"“{course.title}” was deleted.")
    return redirect("courses:studio")


@trainer_required
def course_manage(request, slug):
    course = _managed_course(request, slug)
    modules = list(course.modules.prefetch_related("lessons"))
    quizzes = list(course.quizzes.all())
    for quiz in quizzes:
        quiz.num_questions = quiz.questions.count()
        quiz.num_attempts = quiz.attempts.count()
    total_lessons = sum(m.lessons.count() for m in modules)
    enrolled_count = Enrollment.objects.filter(course=course).count()
    return render(request, "courses/manage.html", {
        "course": course,
        "modules": modules,
        "quizzes": quizzes,
        "total_lessons": total_lessons,
        "enrolled_count": enrolled_count,
        "module_form": ModuleForm(initial={"order": len(modules) + 1}),
    })


@trainer_required
def course_learners(request, slug):
    course = _managed_course(request, slug)
    enrollments = list(Enrollment.objects.filter(course=course).select_related("user", "last_lesson"))
    lesson_ids = list(course.lessons().values_list("id", flat=True))
    quiz_ids = list(course.quizzes.values_list("id", flat=True))
    best, attempts_count, passed_map = {}, defaultdict(int), defaultdict(bool)
    for uid, score, passed in Attempt.objects.filter(quiz_id__in=quiz_ids).values_list("user_id", "score", "passed"):
        best[uid] = max(best.get(uid, 0), score)
        attempts_count[uid] += 1
        if passed:
            passed_map[uid] = True
    done_lessons = defaultdict(int)
    for uid in LessonProgress.objects.filter(lesson_id__in=lesson_ids).values_list("user_id", flat=True):
        done_lessons[uid] += 1
    notes_count = defaultdict(int)
    replies_count = defaultdict(int)
    for uid, reply in MentorNote.objects.filter(course=course).values_list("learner_id", "learner_reply"):
        notes_count[uid] += 1
        if reply:
            replies_count[uid] += 1
    for e in enrollments:
        e.progress = course_progress(e.user, course)
        e.best_score = best.get(e.user_id)
        e.done_lessons = done_lessons[e.user_id]
        e.total_lessons = len(lesson_ids)
        e.attempts_count = attempts_count[e.user_id]
        e.mentor_notes_count = notes_count[e.user_id]
        e.replies_count = replies_count[e.user_id]
        e.needs_attention = (not e.is_completed) and (
            (e.best_score is not None and not passed_map[e.user_id]) or e.progress < 40
        )
    return render(request, "courses/learners.html", {
        "course": course,
        "enrollments": enrollments,
        "attention_count": sum(1 for e in enrollments if e.needs_attention),
    })


def _learner_course_snapshot(course, learner):
    """Build detailed lesson, quiz, missed-question, and mentor context for one learner."""
    modules = list(course.modules.prefetch_related("lessons"))
    lessons = [l for m in modules for l in m.lessons.all()]
    progress_rows = {
        lp.lesson_id: lp.completed_at
        for lp in LessonProgress.objects.filter(user=learner, lesson_id__in=[l.pk for l in lessons])
    }
    for m in modules:
        m.lesson_list = list(m.lessons.all())
        for l in m.lesson_list:
            l.done = l.pk in progress_rows
            l.done_at = progress_rows.get(l.pk)

    quizzes = list(course.quizzes.prefetch_related("questions__choices"))
    attempts = list(
        Attempt.objects.filter(user=learner, quiz_id__in=[q.pk for q in quizzes])
        .select_related("quiz")
    )
    attempts_by_quiz = defaultdict(list)
    for a in attempts:
        attempts_by_quiz[a.quiz_id].append(a)

    missed_questions = []
    seen_q = set()
    for qz in quizzes:
        qz_attempts = attempts_by_quiz[qz.pk]
        qz.learner_attempts = qz_attempts
        qz.learner_best = max((a.score for a in qz_attempts), default=None)
        qz.learner_passed = any(a.passed for a in qz_attempts)
        qz.num_questions = qz.questions.count()
        if qz_attempts:
            latest = qz_attempts[0]
            for question in qz.questions.all():
                picked = (latest.answers or {}).get(str(question.pk))
                right = next((c for c in question.choices.all() if c.is_correct), None)
                if right and picked != str(right.pk) and question.pk not in seen_q:
                    seen_q.add(question.pk)
                    picked_choice = next((c for c in question.choices.all() if str(c.pk) == picked), None)
                    missed_questions.append({
                        "quiz": qz,
                        "question": question,
                        "picked_text": picked_choice.text if picked_choice else "Skipped",
                        "right_text": right.text,
                    })

    return {
        "modules": modules,
        "lessons": lessons,
        "done_lessons_count": len(progress_rows),
        "total_lessons_count": len(lessons),
        "progress": course_progress(learner, course),
        "quizzes": quizzes,
        "attempts": attempts,
        "missed_questions": missed_questions[:8],
    }


@trainer_required
def course_learner_detail(request, slug, user_id):
    course = _managed_course(request, slug)
    learner = get_object_or_404(User, pk=user_id)
    enrollment = get_object_or_404(Enrollment.objects.select_related("last_lesson"), course=course, user=learner)

    form = MentorNoteForm(request.POST or None, course=course)
    if request.method == "POST" and form.is_valid():
        note = form.save(commit=False)
        note.course = course
        note.learner = learner
        note.trainer = request.user
        note.save()
        messages.success(request, f"Mentor guidance sent to {learner.display_name}.")
        return redirect("courses:learner_detail", slug=course.slug, user_id=learner.pk)

    snap = _learner_course_snapshot(course, learner)
    mentor_notes = list(
        MentorNote.objects.filter(course=course, learner=learner)
        .select_related("trainer", "recommended_lesson", "recommended_quiz")
    )
    learner_pts = points_for([learner.pk])[learner.pk]
    certificate = Certificate.objects.filter(course=course, user=learner).first()
    return render(request, "courses/learner_detail.html", {
        "course": course,
        "learner": learner,
        "enrollment": enrollment,
        "certificate": certificate,
        "learner_points": learner_pts,
        "learner_level": level_for(learner_pts),
        "mentor_form": form,
        "mentor_notes": mentor_notes,
        "ai_enabled": bool(settings.GEMINI_API_KEY),
        **snap,
    })


@trainer_required
@require_POST
def course_learner_ai_mentor(request, slug, user_id):
    """Draft personalized mentor feedback for a learner using their actual course progress & missed MCQs."""
    course = _managed_course(request, slug)
    learner = get_object_or_404(User, pk=user_id)
    get_object_or_404(Enrollment, course=course, user=learner)
    snap = _learner_course_snapshot(course, learner)

    pending_lessons = [l.title for l in snap["lessons"] if not l.done][:5]
    quiz_summary = [
        f"{q.title}: {'Passed ' + str(round(q.learner_best)) + '%' if q.learner_passed else (f'Best {q.learner_best:.0f}% (Not passed)' if q.learner_best is not None else 'Not attempted')}"
        for q in snap["quizzes"]
    ]
    missed_summary = [
        f"Q: {m['question'].text[:120]} (Learner picked: {m['picked_text']} | Correct: {m['right_text']})"
        for m in snap["missed_questions"][:4]
    ]

    prompt = (
        f"Trainer Name: {request.user.display_name}\n"
        f"Learner Name: {learner.display_name} ({learner.designation or learner.department or 'Learner'})\n"
        f"Course: {course.title} ({course.get_level_display()})\n"
        f"Overall Progress: {snap['progress']}% ({snap['done_lessons_count']}/{snap['total_lessons_count']} lessons completed)\n"
        f"Pending Lessons: {', '.join(pending_lessons) or 'All lessons completed'}\n"
        f"Assessments: {'; '.join(quiz_summary) or 'No quizzes'}\n"
        + (f"Recent Missed Questions:\n- " + "\n- ".join(missed_summary) + "\n" if missed_summary else "")
        + '\nWrite encouraging, specific, mentor-style feedback and a concrete next action.\n'
        + 'Return ONLY valid JSON (no markdown fences) matching:\n'
        + '{"title":"Short motivating subject line (max 80 chars)","message":"3-5 concise sentences addressing their actual progress, weak concepts if any, and exact next step."}'
    )
    reply, error = generate_gemini_reply(
        prompt,
        system_instruction="You are a supportive corporate trainer mentoring a learner based strictly on their progress data.",
        temperature=0.35,
        max_output_tokens=500,
    )
    if not reply:
        return JsonResponse({"error": error}, status=502)
    import re
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip(), flags=re.IGNORECASE).strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not m:
            return JsonResponse({"title": f"Next steps for {course.title}", "message": cleaned[:800]})
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return JsonResponse({"title": f"Next steps for {course.title}", "message": cleaned[:800]})
    return JsonResponse({
        "title": str(data.get("title") or f"Mentor feedback: {course.title}").strip()[:150],
        "message": str(data.get("message") or "").strip(),
    })


@login_required
@require_POST
def mentor_note_reply(request, pk):
    note = get_object_or_404(MentorNote.objects.select_related("course"), pk=pk)
    if note.learner_id != request.user.pk and not can_manage_course(request.user, note.course):
        raise PermissionDenied
    reply_text = (request.POST.get("learner_reply") or "").strip()
    if reply_text:
        note.learner_reply = reply_text[:1500]
        note.replied_at = timezone.now()
        note.is_read = True
        note.save(update_fields=["learner_reply", "replied_at", "is_read"])
        messages.success(request, "Your reply has been sent to your trainer.")
    return redirect(request.META.get("HTTP_REFERER") or "core:dashboard")


@trainer_required
@require_POST
def mentor_note_delete(request, pk):
    note = get_object_or_404(MentorNote.objects.select_related("course"), pk=pk)
    if not can_manage_course(request.user, note.course):
        raise PermissionDenied
    slug, lid = note.course.slug, note.learner_id
    note.delete()
    messages.success(request, "Mentor note removed.")
    return redirect("courses:learner_detail", slug=slug, user_id=lid)


@trainer_required
@require_POST
def module_add(request, slug):
    course = _managed_course(request, slug)
    form = ModuleForm(request.POST)
    if form.is_valid():
        module = form.save(commit=False)
        module.course = course
        module.save()
        messages.success(request, f"Module “{module.title}” added.")
    return redirect("courses:manage", slug=slug)


@trainer_required
def module_edit(request, pk):
    module = get_object_or_404(Module.objects.select_related("course"), pk=pk)
    course = _managed_course(request, module.course.slug)
    form = ModuleForm(request.POST or None, instance=module)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Module updated.")
        return redirect("courses:manage", slug=course.slug)
    return render(request, "courses/simple_form.html", {
        "form": form, "course": course, "title": "Edit module", "back": course,
    })


@trainer_required
@require_POST
def module_delete(request, pk):
    module = get_object_or_404(Module.objects.select_related("course"), pk=pk)
    course = _managed_course(request, module.course.slug)
    module.delete()
    messages.success(request, "Module deleted.")
    return redirect("courses:manage", slug=course.slug)


@trainer_required
def lesson_form(request, module_pk=None, pk=None):
    lesson = get_object_or_404(Lesson.objects.select_related("module__course"), pk=pk) if pk else None
    module = lesson.module if lesson else get_object_or_404(Module.objects.select_related("course"), pk=module_pk)
    course = _managed_course(request, module.course.slug)
    initial = {} if lesson else {"order": module.lessons.count() + 1}
    form = LessonForm(request.POST or None, request.FILES or None, instance=lesson, initial=initial)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.module = module
        obj.save()
        messages.success(request, "Lesson saved.")
        return redirect("courses:manage", slug=course.slug)
    return render(request, "courses/lesson_form.html", {"form": form, "course": course, "module": module, "lesson": lesson})


@trainer_required
@require_POST
def lesson_delete(request, pk):
    lesson = get_object_or_404(Lesson.objects.select_related("module__course"), pk=pk)
    course = _managed_course(request, lesson.module.course.slug)
    lesson.delete()
    messages.success(request, "Lesson deleted.")
    return redirect("courses:manage", slug=course.slug)
