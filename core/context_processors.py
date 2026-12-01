from .models import Announcement


def portal(request):
    """Global template context: recent notifications for the right-side drawer."""
    if not request.user.is_authenticated:
        return {}
    notes = list(Announcement.objects.select_related("author")[:25])
    return {
        "latest_announcement": notes[0] if notes else None,
        "portal_notifications": notes,
    }
