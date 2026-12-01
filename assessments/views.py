import json
import random
import re
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import can_manage_course, trainer_required
from core.ai import generate_gemini_reply
from courses.models import Course, Enrollment
from courses.services import check_course_completion

from .forms import QuestionForm, QuizForm
from .models import Attempt, Choice, Question, Quiz


def _can_take(user, quiz):
    return quiz.course.is_published or Enrollment.objects.filter(user=user, course=quiz.course).exists()


def _managed_quiz(request, pk):
    quiz = get_object_or_404(Quiz.objects.select_related("course"), pk=pk)
    if not can_manage_course(request.user, quiz.course):
        raise PermissionDenied
    return quiz


@login_required
def my_assessments(request):
    published_ids = list(Course.objects.filter(status=Course.Status.PUBLISHED).values_list("id", flat=True))
    enrolled_ids = list(Enrollment.objects.filter(user=request.user).values_list("course_id", flat=True))
    visible_course_ids = list(set(published_ids) | set(enrolled_ids))

    quizzes = list(Quiz.objects.filter(course_id__in=visible_course_ids).select_related("course", "course__category"))
    attempts = list(Attempt.objects.filter(user=request.user).select_related("quiz", "quiz__course"))

    # Question counts in one flat query (MongoDB-safe)
    q_counts = {}
    for qid in Question.objects.filter(quiz_id__in=[q.pk for q in quizzes]).values_list("quiz_id", flat=True):
        q_counts[qid] = q_counts.get(qid, 0) + 1

    today = timezone.localdate()
    today_count = 0
    for quiz in quizzes:
        mine = [a for a in attempts if a.quiz_id == quiz.pk]
        quiz.best = max((a.score for a in mine), default=None)
        quiz.passed = any(a.passed for a in mine)
        quiz.num_attempts = len(mine)
        quiz.latest_attempt = mine[0] if mine else None
        quiz.num_questions = q_counts.get(quiz.pk, 0)
        quiz.remaining = None if quiz.max_attempts == 0 else max(quiz.max_attempts - len(mine), 0)
        quiz.is_today = timezone.localtime(quiz.created_at).date() == today
        if quiz.is_today:
            today_count += 1

    pending_total = sum(1 for q in quizzes if not q.passed)
    passed_total = sum(1 for q in quizzes if q.passed)

    # Filters: tab (all / today), search by exam name (q), filter by date, sort newest/oldest
    tab = request.GET.get("tab", "all")
    if tab not in ("all", "today"):
        tab = "all"
    q_text = request.GET.get("q", "").strip()
    date_str = request.GET.get("date", "").strip()
    sort = request.GET.get("sort", "newest")
    if sort not in ("newest", "oldest"):
        sort = "newest"

    filtered = list(quizzes)
    if tab == "today":
        filtered = [qz for qz in filtered if qz.is_today]
    if q_text:
        needle = q_text.lower()
        filtered = [qz for qz in filtered if needle in qz.title.lower() or needle in qz.course.title.lower()]
    if date_str:
        filtered = [qz for qz in filtered if timezone.localtime(qz.created_at).strftime("%Y-%m-%d") == date_str]

    filtered.sort(key=lambda qz: qz.created_at, reverse=(sort == "newest"))

    scores = [a.score for a in attempts]
    return render(request, "assessments/my_assessments.html", {
        "tests": filtered,
        "all_count": len(quizzes),
        "today_count": today_count,
        "pending_count": pending_total,
        "passed_count": passed_total,
        "passed": [qz for qz in quizzes if qz.passed],
        "attempts": attempts[:15],
        "avg_score": round(sum(scores) / len(scores)) if scores else None,
        "pass_rate": round(sum(a.passed for a in attempts) * 100 / len(attempts)) if attempts else None,
        "chart_labels": [a.submitted_at.strftime("%d %b") for a in reversed(attempts[:10])],
        "chart_values": [round(a.score) for a in reversed(attempts[:10])],
        "tab": tab,
        "q": q_text,
        "date": date_str,
        "sort": sort,
    })


@login_required
def quiz_detail(request, pk):
    quiz = get_object_or_404(Quiz.objects.select_related("course"), pk=pk)
    manager = can_manage_course(request.user, quiz.course)
    if not manager and not _can_take(request.user, quiz):
        messages.info(request, "This assessment is not published yet.")
        return redirect(quiz.course)
    attempts = list(Attempt.objects.filter(user=request.user, quiz=quiz))
    remaining = None if quiz.max_attempts == 0 else max(quiz.max_attempts - len(attempts), 0)
    return render(request, "assessments/quiz_detail.html", {
        "quiz": quiz,
        "num_questions": quiz.questions.count(),
        "total_points": sum(quiz.questions.values_list("points", flat=True)),
        "attempts": attempts,
        "best": max((a.score for a in attempts), default=None),
        "passed": any(a.passed for a in attempts),
        "remaining": remaining,
        "can_attempt": (remaining is None or remaining > 0) and quiz.questions.exists() and _can_take(request.user, quiz),
        "is_manager": manager,
    })


@login_required
def quiz_take(request, pk):
    quiz = get_object_or_404(Quiz.objects.select_related("course"), pk=pk)
    if not _can_take(request.user, quiz):
        raise PermissionDenied
    if quiz.course.is_published:
        Enrollment.objects.get_or_create(user=request.user, course=quiz.course)
    used = Attempt.objects.filter(user=request.user, quiz=quiz).count()
    if quiz.max_attempts and used >= quiz.max_attempts:
        messages.error(request, "You have used all attempts for this assessment.")
        return redirect(quiz)
    questions = list(quiz.questions.prefetch_related("choices"))
    if not questions:
        messages.info(request, "This assessment has no questions yet.")
        return redirect(quiz)
    session_key = f"quiz_start_{quiz.pk}"

    if request.method == "POST":
        started = request.session.pop(session_key, None)
        started_at = datetime.fromisoformat(started) if started else timezone.now()
        answers, earned, total, correct = {}, 0, 0, 0
        for q in questions:
            total += q.points
            picked = request.POST.get(f"q_{q.pk}")
            right = next((c for c in q.choices.all() if c.is_correct), None)
            if picked:
                answers[str(q.pk)] = picked
            if right and picked == str(right.pk):
                earned += q.points
                correct += 1
        score = round(earned * 100 / total, 1) if total else 0
        attempt = Attempt.objects.create(
            user=request.user, quiz=quiz, score=score, correct_count=correct,
            total_questions=len(questions), passed=score >= quiz.pass_mark,
            answers=answers, started_at=started_at, submitted_at=timezone.now(),
        )
        certificate = check_course_completion(request.user, quiz.course) if attempt.passed else None
        if certificate:
            messages.success(request, f"🎉 You passed and completed “{quiz.course.title}”! Your certificate is ready.")
        elif attempt.passed:
            messages.success(request, f"Well done — you passed with {score:.0f}%.")
        else:
            messages.warning(request, f"You scored {score:.0f}%. The pass mark is {quiz.pass_mark}%. Review and try again.")
        return redirect("assessments:result", pk=attempt.pk)

    request.session[session_key] = timezone.now().isoformat()
    if quiz.shuffle_questions:
        random.shuffle(questions)
    for q in questions:
        q.choice_list = list(q.choices.all())
    return render(request, "assessments/quiz_take.html", {
        "quiz": quiz, "questions": questions, "attempt_number": used + 1,
        "time_limit_seconds": quiz.time_limit_minutes * 60,
    })


@login_required
def attempt_result(request, pk):
    attempt = get_object_or_404(Attempt.objects.select_related("quiz", "quiz__course", "user"), pk=pk)
    if attempt.user != request.user and not can_manage_course(request.user, attempt.quiz.course):
        raise PermissionDenied
    review = []
    for q in attempt.quiz.questions.prefetch_related("choices"):
        picked = attempt.answers.get(str(q.pk))
        choices = [
            {"text": c.text, "is_correct": c.is_correct, "picked": picked == str(c.pk)}
            for c in q.choices.all()
        ]
        review.append({
            "question": q,
            "choices": choices,
            "correct": any(c["is_correct"] and c["picked"] for c in choices),
            "skipped": picked is None,
        })
    return render(request, "assessments/result.html", {"attempt": attempt, "quiz": attempt.quiz, "review": review})


# ---------------------------------------------------------------- trainers

@trainer_required
def quiz_create(request, slug):
    course = get_object_or_404(Course, slug=slug)
    if not can_manage_course(request.user, course):
        raise PermissionDenied
    form = QuizForm(request.POST or None, initial={"title": f"{course.title} — Assessment"})
    if request.method == "POST" and form.is_valid():
        quiz = form.save(commit=False)
        quiz.course = course
        quiz.save()
        messages.success(request, "Assessment created. Add some questions.")
        return redirect("assessments:builder", pk=quiz.pk)
    return render(request, "assessments/quiz_form.html", {"form": form, "course": course})


@trainer_required
def quiz_builder(request, pk):
    quiz = _managed_quiz(request, pk)
    settings_form = QuizForm(instance=quiz)
    question_form = QuestionForm()
    if request.method == "POST":
        if "save_settings" in request.POST:
            settings_form = QuizForm(request.POST, instance=quiz)
            if settings_form.is_valid():
                settings_form.save()
                messages.success(request, "Assessment settings saved.")
                return redirect("assessments:builder", pk=quiz.pk)
        else:
            question_form = QuestionForm(request.POST)
            if question_form.is_valid():
                data = question_form.cleaned_data
                question = Question.objects.create(
                    quiz=quiz, text=data["text"], explanation=data["explanation"],
                    points=data["points"], order=quiz.questions.count() + 1,
                )
                for i in range(1, 5):
                    if data[f"choice_{i}"]:
                        Choice.objects.create(question=question, text=data[f"choice_{i}"], is_correct=data["correct"] == str(i))
                messages.success(request, "Question added.")
                return redirect("assessments:builder", pk=quiz.pk)
    questions = list(quiz.questions.prefetch_related("choices"))
    attempts = list(quiz.attempts.select_related("user")[:20])
    return render(request, "assessments/builder.html", {
        "quiz": quiz, "questions": questions, "settings_form": settings_form,
        "question_form": question_form, "attempts": attempts,
        "pass_rate": round(sum(a.passed for a in attempts) * 100 / len(attempts)) if attempts else None,
    })


@trainer_required
@require_POST
def question_delete(request, pk):
    question = get_object_or_404(Question.objects.select_related("quiz__course"), pk=pk)
    quiz = _managed_quiz(request, question.quiz_id)
    question.delete()
    messages.success(request, "Question removed.")
    return redirect("assessments:builder", pk=quiz.pk)


@trainer_required
@require_POST
def quiz_delete(request, pk):
    quiz = _managed_quiz(request, pk)
    slug = quiz.course.slug
    quiz.delete()
    messages.success(request, "Assessment deleted.")
    return redirect("courses:manage", slug=slug)


@trainer_required
@require_POST
def quiz_ai_question(request, pk):
    """Draft a multiple-choice quiz question via Gemini AI for Trainer review."""
    quiz = _managed_quiz(request, pk)
    try:
        payload = json.loads(request.body.decode("utf-8")) if request.body else {}
    except json.JSONDecodeError:
        payload = {}
    topic = (payload.get("topic") or "").strip()
    existing = list(quiz.questions.values_list("text", flat=True)[:10])

    prompt = (
        f"Course: {quiz.course.title} ({quiz.course.get_level_display()})\n"
        f"Assessment: {quiz.title}\n"
        f"Summary: {quiz.course.summary}\n"
        + (f"Requested topic: {topic}\n" if topic else "")
        + (f"Avoid repeating existing questions: {existing}\n" if existing else "")
        + '\nReturn ONLY valid JSON (no markdown fences) matching:\n'
        '{"text":"Question stem?","choice_1":"Option A","choice_2":"Option B","choice_3":"Option C","choice_4":"Option D","correct":"1","explanation":"Why this option is right."}\n'
        '"correct" MUST be one of "1", "2", "3", or "4".'
    )
    reply, error = generate_gemini_reply(
        prompt,
        system_instruction="You write clear, accurate corporate training multiple-choice questions and return strict JSON.",
        temperature=0.35,
        max_output_tokens=600,
    )
    if not reply:
        return JsonResponse({"error": error}, status=502)

    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip(), flags=re.IGNORECASE).strip()
    try:
        draft = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            return JsonResponse({"error": "AI returned an unreadable draft. Please try again."}, status=502)
        try:
            draft = json.loads(match.group(0))
        except json.JSONDecodeError:
            return JsonResponse({"error": "AI returned an invalid JSON draft. Please try again."}, status=502)

    correct = str(draft.get("correct") or "1")
    if correct not in {"1", "2", "3", "4"}:
        correct = "1"
    return JsonResponse({
        "text": str(draft.get("text") or "").strip(),
        "choice_1": str(draft.get("choice_1") or "").strip(),
        "choice_2": str(draft.get("choice_2") or "").strip(),
        "choice_3": str(draft.get("choice_3") or "").strip(),
        "choice_4": str(draft.get("choice_4") or "").strip(),
        "correct": correct,
        "explanation": str(draft.get("explanation") or "").strip(),
    })
