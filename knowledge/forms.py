import os

from django import forms

from core.forms import StyledFormMixin

from .models import Comment, Post

MAX_IMAGE_BYTES = 5 * 1024 * 1024
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


class PostForm(StyledFormMixin, forms.ModelForm):
    remove_image = forms.BooleanField(required=False, label="Remove current screenshot")

    class Meta:
        model = Post
        fields = ["title", "kind", "tags", "image", "link", "body"]
        labels = {"image": "Image (optional)"}
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Clear, descriptive title (e.g. How I fixed N+1 queries in Django)"}),
            "tags": forms.TextInput(attrs={"placeholder": "e.g. react, python, dsa, interview"}),
            "link": forms.URLInput(attrs={"placeholder": "https://... (optional)"}),
            "body": forms.Textarea(attrs={"rows": 8, "placeholder": "Write your question, tip, code snippet, or takeaways…"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["image"].widget.attrs.update({"accept": "image/png,image/jpeg,image/webp,image/gif"})
        if not (self.instance and self.instance.pk and self.instance.image):
            self.fields.pop("remove_image", None)

    def clean_image(self):
        img = self.cleaned_data.get("image")
        if not img or not hasattr(img, "size"):
            return img
        if img.size > MAX_IMAGE_BYTES:
            raise forms.ValidationError("Screenshot must be 5 MB or smaller.")
        _, ext = os.path.splitext(getattr(img, "name", "") or "")
        if ext and ext.lower() not in ALLOWED_IMAGE_EXTS:
            raise forms.ValidationError("Allowed image types: PNG, JPG, WebP, or GIF.")
        return img

    def clean_tags(self):
        raw = self.cleaned_data.get("tags", "")
        seen, cleaned = set(), []
        for part in raw.split(","):
            tag = part.strip().lstrip("#").lower()
            if tag and tag not in seen:
                seen.add(tag)
                cleaned.append(tag)
        return ", ".join(cleaned[:8])


class CommentForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = Comment
        fields = ["body"]
        labels = {"body": ""}
        widgets = {"body": forms.Textarea(attrs={"rows": 3, "placeholder": "Add to the discussion or answer…"})}

    def clean_body(self):
        text = (self.cleaned_data.get("body") or "").strip()
        if not text:
            raise forms.ValidationError("Please write a comment before posting.")
        return text
