import re

from rest_framework.filters import SearchFilter

from patient.services import normalize_phone


class PhoneAwareSearchFilter(SearchFilter):
    """Find a patient by phone however the number is typed (+880..., 880..., 01...)."""

    def get_search_terms(self, request):
        return [
            normalize_phone(term) if re.fullmatch(r'\+?\d{10,15}', term) else term
            for term in super().get_search_terms(request)
        ]
