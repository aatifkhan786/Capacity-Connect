from django import forms

from core.forms import StyledFormMixin

from .models import Course, Lesson, MentorNote, Module, Review


class CourseForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Course
        fields = [
            "title", "summary", "category", "level", "duration_hours", "status",
            "is_mandatory", "description", "outcomes", "competencies",
        ]
        widgets = {
            "competencies": forms.CheckboxSelectMultiple,
            "description": forms.Textarea(attrs={"rows": 8}),
            "outcomes": forms.Textarea(attrs={"rows": 4, "placeholder": "One outcome per line"}),
        }


class ModuleForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Module
        fields = ["title", "description", "order"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Module title, e.g. Getting started"}),
            "description": forms.TextInput(attrs={"placeholder": "Short description (optional)"}),
            "order": forms.NumberInput(attrs={"placeholder": "Order", "min": 1}),
        }


class LessonForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Lesson
        fields = ["title", "duration_minutes", "order", "video_url", "attachment", "content"]
        widgets = {"content": forms.Textarea(attrs={"rows": 14})}


class ReviewForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Review
        fields = ["rating", "comment"]
        widgets = {"comment": forms.Textarea(attrs={"rows": 3, "placeholder": "What did you find most useful?"})}


class MentorNoteForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = MentorNote
        fields = ["kind", "title", "message", "recommended_lesson", "recommended_quiz"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "e.g. Focus on Module 2 & retake assessment"}),
            "message": forms.Textarea(attrs={
                "rows": 4,
                "placeholder": "Write personalized feedback, weak-area tips, or exam instructions for this learner…",
            }),
        }
        labels = {
            "kind": "Action Type",
            "title": "Guidance / Task Title",
            "message": "Personalized Mentor Message",
            "recommended_lesson": "Recommend a Lesson to Revise (Optional)",
            "recommended_quiz": "Assign an Exam / Quiz (Optional)",
        }

    def __init__(self, *args, course=None, **kwargs):
        super().__init__(*args, **kwargs)
        if course is not None:
            from assessments.models import Quiz
            self.fields["recommended_lesson"].queryset = Lesson.objects.filter(module__course=course).select_related("module")
            self.fields["recommended_quiz"].queryset = Quiz.objects.filter(course=course)
        self.fields["recommended_lesson"].required = False
        self.fields["recommended_quiz"].required = False
