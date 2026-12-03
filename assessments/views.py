import json
import random
import re
from datetime import datetime

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import can_manage_course, trainer_required
from accounts.models import User
from core.ai import generate_gemini_reply
from courses.models import Course, Enrollment, MentorNote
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
    mentor_assignments = list(
        MentorNote.objects.filter(learner=request.user, recommended_quiz__isnull=False)
        .select_related("trainer", "course", "recommended_quiz")[:6]
    )
    assigned_quiz_ids = {m.recommended_quiz_id for m in mentor_assignments}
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
        "mentor_assignments": mentor_assignments,
        "assigned_quiz_ids": assigned_quiz_ids,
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
    for_learner_id = (request.GET.get("for_learner") or request.POST.get("for_learner") or "").strip()
    target_learner = User.objects.filter(pk=for_learner_id).first() if for_learner_id else None
    initial = {"title": f"{course.title} — Assessment"}
    if target_learner:
        initial["title"] = f"{course.title} — Mentor Practice Exam ({target_learner.display_name})"
    form = QuizForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        quiz = form.save(commit=False)
        quiz.course = course
        quiz.save()
        if target_learner:
            MentorNote.objects.create(
                course=course,
                learner=target_learner,
                trainer=request.user,
                kind=MentorNote.Kind.EXAM,
                title=f"Mentor Exam Assigned: {quiz.title}",
                message=f"I created this targeted assessment ({quiz.title}) to help strengthen your mastery in {course.title}.",
                recommended_quiz=quiz,
            )
            messages.success(request, f"Assessment created and assigned to {target_learner.display_name}. Now add questions below.")
        else:
            messages.success(request, "Assessment created. Add some questions manually or with AI.")
        return redirect("assessments:builder", pk=quiz.pk)
    return render(request, "assessments/quiz_form.html", {
        "form": form,
        "course": course,
        "target_learner": target_learner,
    })


def _create_question_from_dict(quiz, item, order):
    text = str(item.get("text") or "").strip()
    c1 = str(item.get("choice_1") or "").strip()
    c2 = str(item.get("choice_2") or "").strip()
    c3 = str(item.get("choice_3") or "").strip()
    c4 = str(item.get("choice_4") or "").strip()
    if not text or not c1 or not c2:
        return None
    correct = str(item.get("correct") or "1").strip()
    choices_list = [("1", c1), ("2", c2), ("3", c3), ("4", c4)]
    valid_keys = {k for k, v in choices_list if v}
    if correct not in valid_keys:
        correct = "1"
    try:
        points = max(1, min(10, int(item.get("points") or 1)))
    except (TypeError, ValueError):
        points = 1
    question = Question.objects.create(
        quiz=quiz,
        text=text,
        explanation=str(item.get("explanation") or "").strip(),
        points=points,
        order=order,
    )
    for k, val in choices_list:
        if val:
            Choice.objects.create(question=question, text=val[:255], is_correct=(correct == k))
    return question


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
                _create_question_from_dict(quiz, data, quiz.questions.count() + 1)
                messages.success(request, "Question added to assessment.")
                return redirect("assessments:builder", pk=quiz.pk)
    questions = list(quiz.questions.prefetch_related("choices"))
    attempts = list(quiz.attempts.select_related("user")[:20])
    modules = list(quiz.course.modules.prefetch_related("lessons"))
    topic_suggestions = [m.title for m in modules]
    for m in modules:
        for l in m.lessons.all():
            if len(topic_suggestions) < 8:
                topic_suggestions.append(l.title)
    return render(request, "assessments/builder.html", {
        "quiz": quiz,
        "questions": questions,
        "settings_form": settings_form,
        "question_form": question_form,
        "attempts": attempts,
        "pass_rate": round(sum(a.passed for a in attempts) * 100 / len(attempts)) if attempts else None,
        "topic_suggestions": topic_suggestions,
        "ai_enabled": bool(settings.GEMINI_API_KEY),
    })


@trainer_required
def question_edit(request, pk):
    question = get_object_or_404(Question.objects.select_related("quiz__course"), pk=pk)
    quiz = _managed_quiz(request, question.quiz_id)
    existing_choices = list(question.choices.all())
    correct_idx = "1"
    initial = {
        "text": question.text,
        "explanation": question.explanation,
        "points": question.points,
    }
    for i, ch in enumerate(existing_choices[:4], start=1):
        initial[f"choice_{i}"] = ch.text
        if ch.is_correct:
            correct_idx = str(i)
    initial["correct"] = correct_idx

    form = QuestionForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        question.text = data["text"]
        question.explanation = data["explanation"]
        question.points = data["points"]
        question.save(update_fields=["text", "explanation", "points"])
        # Update existing choices in place where possible to preserve historical attempt IDs
        new_vals = [data[f"choice_{i}"] for i in range(1, 5)]
        for i, val in enumerate(new_vals, start=1):
            is_corr = data["correct"] == str(i)
            if i - 1 < len(existing_choices):
                ch = existing_choices[i - 1]
                if val:
                    ch.text = val
                    ch.is_correct = is_corr
                    ch.save(update_fields=["text", "is_correct"])
                else:
                    ch.delete()
            elif val:
                Choice.objects.create(question=question, text=val, is_correct=is_corr)
        messages.success(request, "Question updated.")
        return redirect("assessments:builder", pk=quiz.pk)
    return render(request, "assessments/question_edit.html", {"form": form, "quiz": quiz, "question": question})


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


def _normalize_ai_question(draft, default_points=1):
    correct = str(draft.get("correct") or "1").strip()
    if correct not in {"1", "2", "3", "4"}:
        correct = "1"
    return {
        "text": str(draft.get("text") or "").strip(),
        "choice_1": str(draft.get("choice_1") or "").strip(),
        "choice_2": str(draft.get("choice_2") or "").strip(),
        "choice_3": str(draft.get("choice_3") or "").strip(),
        "choice_4": str(draft.get("choice_4") or "").strip(),
        "correct": correct,
        "explanation": str(draft.get("explanation") or "").strip(),
        "points": default_points,
    }


def _parse_ai_questions(reply):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", reply.strip(), flags=re.IGNORECASE).strip()
    parsed = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        for pattern in (r"\{.*\}", r"\[.*\]"):
            match = re.search(pattern, cleaned, re.DOTALL)
            if match:
                try:
                    parsed = json.loads(match.group(0))
                    break
                except json.JSONDecodeError:
                    continue
    if parsed is None:
        return None
    if isinstance(parsed, dict):
        if isinstance(parsed.get("questions"), list):
            return [q for q in parsed["questions"] if isinstance(q, dict)]
        return [parsed]
    if isinstance(parsed, list):
        return [q for q in parsed if isinstance(q, dict)]
    return None


@trainer_required
@require_POST
def quiz_ai_question(request, pk):
    """Generate 1-5 high-quality MCQs via Gemini AI from detailed trainer specs."""
    quiz = _managed_quiz(request, pk)
    try:
        payload = json.loads(request.body.decode("utf-8")) if request.body else {}
    except json.JSONDecodeError:
        payload = {}

    topic = (payload.get("topic") or "").strip()
    core_subject = (payload.get("core_subject") or "").strip()
    difficulty = (payload.get("difficulty") or quiz.course.get_level_display()).strip()
    style = (payload.get("style") or "conceptual").strip()
    notes = (payload.get("notes") or "").strip()
    auto_add = bool(payload.get("auto_add"))
    try:
        count = max(1, min(5, int(payload.get("count") or 1)))
    except (TypeError, ValueError):
        count = 1
    try:
        points = max(1, min(10, int(payload.get("points") or 1)))
    except (TypeError, ValueError):
        points = 1

    existing = list(quiz.questions.values_list("text", flat=True)[:15])
    style_desc = {
        "conceptual": "Conceptual understanding and clear core principles",
        "scenario": "Realistic workplace or applied problem-solving scenario",
        "practical": "Hands-on / code / technical implementation decision",
        "debugging": "Spot the mistake, edge case, or troubleshooting decision",
    }.get(style, "Clear conceptual and applied understanding")

    prompt = (
        f"Course: {quiz.course.title} (Category: {quiz.course.category.name if quiz.course.category else 'General'})\n"
        f"Assessment: {quiz.title}\n"
        f"Course Summary: {quiz.course.summary}\n"
        f"Target Topic / Module: {topic or quiz.title}\n"
        + (f"Core Subject / Key Concepts to Test: {core_subject}\n" if core_subject else "")
        + f"Difficulty Level: {difficulty}\n"
        + f"Question Style: {style_desc}\n"
        + (f"Trainer Instructions / Reference Notes: {notes[:1200]}\n" if notes else "")
        + (f"Avoid repeating existing questions: {existing}\n" if existing else "")
        + f"\nGenerate EXACTLY {count} distinct, high-quality multiple-choice question(s).\n"
        + "Make all 4 options plausible (no joke/obviously wrong distractors) and include a concise educational explanation.\n"
        + 'Return ONLY valid JSON (no markdown fences) matching:\n'
        + '{"questions":[{"text":"Question stem?","choice_1":"Option A","choice_2":"Option B","choice_3":"Option C","choice_4":"Option D","correct":"1","explanation":"Why this option is right."}]}\n'
        + '"correct" MUST be one of "1", "2", "3", or "4".'
    )
    reply, error = generate_gemini_reply(
        prompt,
        system_instruction="You are an expert corporate assessment designer creating accurate, unambiguous MCQs in strict JSON.",
        temperature=0.35,
        max_output_tokens=min(2200, 450 * count + 250),
    )
    if not reply:
        return JsonResponse({"error": error}, status=502)

    raw_items = _parse_ai_questions(reply)
    if not raw_items:
        return JsonResponse({"error": "AI returned an unreadable draft. Please try again."}, status=502)

    drafts = [
        _normalize_ai_question(item, default_points=points)
        for item in raw_items[:count]
    ]
    drafts = [d for d in drafts if d["text"] and d["choice_1"] and d["choice_2"]]
    if not drafts:
        return JsonResponse({"error": "AI returned incomplete options. Please refine your topic and try again."}, status=502)

    saved_count = 0
    if auto_add:
        base_order = quiz.questions.count()
        for idx, d in enumerate(drafts, start=1):
            if _create_question_from_dict(quiz, d, base_order + idx):
                saved_count += 1

    first = drafts[0]
    return JsonResponse({
        "questions": drafts,
        "saved_count": saved_count,
        # Keep backward-compatible top-level keys for single-draft callers
        **first,
    })


@trainer_required
@require_POST
def quiz_ai_save(request, pk):
    """Save one or more AI-drafted MCQs directly into the quiz."""
    quiz = _managed_quiz(request, pk)
    try:
        payload = json.loads(request.body.decode("utf-8")) if request.body else {}
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)
    items = payload.get("questions")
    if not isinstance(items, list) or not items:
        return JsonResponse({"error": "No questions provided to save."}, status=400)
    base_order = quiz.questions.count()
    added = 0
    for idx, item in enumerate(items[:10], start=1):
        if isinstance(item, dict) and _create_question_from_dict(quiz, item, base_order + idx):
            added += 1
    if not added:
        return JsonResponse({"error": "Questions were missing required text or options."}, status=400)
    return JsonResponse({"ok": True, "added": added})
