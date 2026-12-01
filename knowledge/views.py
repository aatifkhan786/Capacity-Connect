from collections import Counter, defaultdict
from urllib.parse import quote_plus

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.models import User

from .forms import CommentForm, PostForm
from .models import Comment, Post


def _can_edit(user, post):
    return post.author_id == user.pk or user.is_portal_admin


def _delete_post_image(image_field):
    if image_field:
        storage, name = image_field.storage, image_field.name
        if name:
            storage.delete(name)


def _whatsapp_share_url(request, post):
    full_url = request.build_absolute_uri(post.get_absolute_url())
    text = f"{post.title} — Capacity Connect Knowledge Hub\n{full_url}"
    return f"https://wa.me/?text={quote_plus(text)}"


def _annotate_posts(posts, user):
    """Attach upvote, comment, bookmark counts and share URLs in flat MongoDB-safe queries."""
    post_list = list(posts)
    ids = [p.pk for p in post_list]
    if not ids:
        return post_list

    comment_counts = Counter(Comment.objects.filter(post_id__in=ids).values_list("post_id", flat=True))

    like_counts = Counter()
    liked_ids = set()
    for pid, uid in Post.likes.through.objects.filter(post_id__in=ids).values_list("post_id", "user_id"):
        like_counts[pid] += 1
        if uid == user.pk:
            liked_ids.add(pid)

    saved_ids = set(
        Post.bookmarks.through.objects.filter(post_id__in=ids, user_id=user.pk).values_list("post_id", flat=True)
    )

    for p in post_list:
        p.num_comments = comment_counts[p.pk]
        p.num_likes = like_counts[p.pk]
        p.is_liked = p.pk in liked_ids
        p.is_saved = p.pk in saved_ids
    return post_list


@login_required
def post_list(request):
    posts_qs = Post.objects.select_related("author")
    q = request.GET.get("q", "").strip()
    kind = request.GET.get("kind", "")
    tag = request.GET.get("tag", "").strip().lower()
    sort = request.GET.get("sort", "latest")
    tab = request.GET.get("tab", "all")

    if tab == "saved":
        saved_pks = list(request.user.saved_posts.values_list("id", flat=True))
        posts_qs = posts_qs.filter(id__in=saved_pks)
    elif tab == "mine":
        posts_qs = posts_qs.filter(author=request.user)

    if q:
        posts_qs = posts_qs.filter(Q(title__icontains=q) | Q(body__icontains=q) | Q(tags__icontains=q))
    if kind:
        posts_qs = posts_qs.filter(kind=kind)
    if tag:
        posts_qs = posts_qs.filter(tags__icontains=tag)

    posts = _annotate_posts(posts_qs, request.user)
    if sort == "top":
        posts.sort(key=lambda p: (p.num_likes, p.num_comments, p.created_at), reverse=True)
    elif sort == "discussed":
        posts.sort(key=lambda p: (p.num_comments, p.num_likes, p.created_at), reverse=True)
    elif sort == "popular":
        posts.sort(key=lambda p: (p.views, p.num_likes, p.created_at), reverse=True)
    elif sort == "unanswered":
        posts = [p for p in posts if p.num_comments == 0]
        posts.sort(key=lambda p: p.created_at, reverse=True)
    else:
        sort = "latest"

    page = Paginator(posts, 12).get_page(request.GET.get("page"))
    for p in page:
        p.abs_url = request.build_absolute_uri(p.get_absolute_url())
        p.whatsapp_url = _whatsapp_share_url(request, p)

    all_tags = Counter(
        t for tags in Post.objects.values_list("tags", flat=True)
        for t in [x.strip().lstrip("#").lower() for x in tags.split(",")] if t
    )
    contributors = Counter(Post.objects.values_list("author_id", flat=True)).most_common(5)
    people = {u.pk: u for u in User.objects.filter(id__in=[uid for uid, _ in contributors])}

    return render(request, "knowledge/list.html", {
        "page": page,
        "total_posts": len(posts),
        "q": q,
        "kind": kind,
        "tag": tag,
        "sort": sort,
        "tab": tab,
        "kinds": Post.Kind.choices,
        "quick_form": PostForm(),
        "tags": all_tags.most_common(14),
        "contributors": [(people[uid], n) for uid, n in contributors if uid in people],
    })


@login_required
def post_detail(request, pk):
    post = get_object_or_404(Post.objects.select_related("author"), pk=pk)
    Post.objects.filter(pk=post.pk).update(views=F("views") + 1)

    form = CommentForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        comment = form.save(commit=False)
        comment.post = post
        comment.author = request.user
        parent_id = (request.POST.get("parent_id") or "").strip()
        if parent_id:
            parent_obj = Comment.objects.filter(pk=parent_id, post=post).first()
            if parent_obj is not None:
                comment.parent = parent_obj
        comment.save()
        messages.success(request, "Reply posted." if comment.parent_id else "Comment posted.")
        return redirect(f"{post.get_absolute_url()}#c-{comment.pk}")

    all_comments = list(post.comments.select_related("author").order_by("created_at"))
    comment_ids = [c.pk for c in all_comments]
    c_like_counts = Counter()
    c_liked_ids = set()
    if comment_ids:
        for cid, uid in Comment.likes.through.objects.filter(comment_id__in=comment_ids).values_list("comment_id", "user_id"):
            c_like_counts[cid] += 1
            if uid == request.user.pk:
                c_liked_ids.add(cid)

    by_id = {}
    for c in all_comments:
        c.num_likes = c_like_counts[c.pk]
        c.is_liked = c.pk in c_liked_ids
        c.can_delete = c.author_id == request.user.pk or request.user.is_portal_admin
        c.child_replies = []
        by_id[c.pk] = c

    top_comments = []
    for c in all_comments:
        if c.parent_id and c.parent_id in by_id:
            by_id[c.parent_id].child_replies.append(c)
        else:
            top_comments.append(c)

    related = Post.objects.exclude(pk=post.pk).filter(kind=post.kind)[:4]
    return render(request, "knowledge/detail.html", {
        "post": post,
        "comments": top_comments,
        "total_comments": len(all_comments),
        "form": form,
        "num_likes": post.likes.count(),
        "is_liked": post.likes.filter(pk=request.user.pk).exists(),
        "is_saved": post.bookmarks.filter(pk=request.user.pk).exists(),
        "can_edit": _can_edit(request.user, post),
        "related": related,
        "abs_url": request.build_absolute_uri(post.get_absolute_url()),
        "whatsapp_url": _whatsapp_share_url(request, post),
    })


@login_required
def post_form(request, pk=None):
    post = get_object_or_404(Post, pk=pk) if pk else None
    if post and not _can_edit(request.user, post):
        raise PermissionDenied
    old_image_name = post.image.name if post and post.image else ""
    form = PostForm(request.POST or None, request.FILES or None, instance=post)
    if request.method == "POST":
        if form.is_valid():
            obj = form.save(commit=False)
            if not post:
                obj.author = request.user
            remove_requested = form.cleaned_data.get("remove_image")
            new_upload = bool(request.FILES.get("image"))
            if remove_requested and not new_upload:
                obj.image = ""
            obj.save()
            if old_image_name and (remove_requested or new_upload) and old_image_name != obj.image.name:
                Post._meta.get_field("image").storage.delete(old_image_name)
            messages.success(request, "Post published to the Knowledge Hub." if not post else "Post updated.")
            return redirect(obj)
        messages.error(request, "Please fix the highlighted errors before publishing.")
    return render(request, "knowledge/form.html", {"form": form, "post": post})


@login_required
@require_POST
def post_delete(request, pk):
    post = get_object_or_404(Post, pk=pk)
    if not _can_edit(request.user, post):
        raise PermissionDenied
    img_field = post.image
    img_name = img_field.name if img_field else ""
    storage = img_field.storage if img_field else None
    post.delete()
    if storage and img_name:
        storage.delete(img_name)
    messages.success(request, "Post deleted.")
    return redirect("knowledge:list")


@login_required
@require_POST
def post_like(request, pk):
    post = get_object_or_404(Post, pk=pk)
    if post.likes.filter(pk=request.user.pk).exists():
        post.likes.remove(request.user)
        liked = False
    else:
        post.likes.add(request.user)
        liked = True
    if request.headers.get("x-requested-with") == "fetch":
        return JsonResponse({"liked": liked, "count": post.likes.count()})
    return redirect(request.META.get("HTTP_REFERER") or post.get_absolute_url())


@login_required
@require_POST
def post_bookmark(request, pk):
    post = get_object_or_404(Post, pk=pk)
    if post.bookmarks.filter(pk=request.user.pk).exists():
        post.bookmarks.remove(request.user)
        saved = False
    else:
        post.bookmarks.add(request.user)
        saved = True
    if request.headers.get("x-requested-with") == "fetch":
        return JsonResponse({"saved": saved})
    return redirect(request.META.get("HTTP_REFERER") or post.get_absolute_url())


@login_required
@require_POST
def comment_like(request, pk):
    comment = get_object_or_404(Comment, pk=pk)
    if comment.likes.filter(pk=request.user.pk).exists():
        comment.likes.remove(request.user)
        liked = False
    else:
        comment.likes.add(request.user)
        liked = True
    if request.headers.get("x-requested-with") == "fetch":
        return JsonResponse({"liked": liked, "count": comment.likes.count()})
    return redirect(f"{comment.post.get_absolute_url()}#c-{comment.pk}")


@login_required
@require_POST
def comment_delete(request, pk):
    comment = get_object_or_404(Comment.objects.select_related("post"), pk=pk)
    if comment.author_id != request.user.pk and not request.user.is_portal_admin:
        raise PermissionDenied
    post_url = comment.post.get_absolute_url()
    comment.delete()
    messages.success(request, "Comment deleted.")
    return redirect(post_url + "#comments")
