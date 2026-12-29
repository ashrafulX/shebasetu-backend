from django.db.models import Q
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ReadOnlyModelViewSet

from api.pagination import DefaultPagination
from api.permissions import IsStaff, is_schema_view
from notification.models import Notification, OutboxMessage
from notification.serializers import NotificationSerializer, OutboxMessageSerializer
from notification.services import NotificationService
from users.models import User

# Create your views here.


class NotificationViewSet(ReadOnlyModelViewSet):
    serializer_class = NotificationSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = DefaultPagination

    def get_queryset(self):
        if is_schema_view(self):
            return Notification.objects.none()
        user = self.request.user
        # Admins may look through everything, but only mark or count their own. ?mine=true lists only their own.
        everything = self.action in ('list', 'retrieve') and self.request.query_params.get('mine') != 'true'
        if everything and (user.is_superuser or user.role == User.ADMIN):
            return Notification.objects.all()
        return Notification.objects.filter(Q(patient__user=user) | Q(user=user))

    @action(detail=False, methods=['get'])
    def unread_count(self, request):
        count = self.get_queryset().filter(read_at__isnull=True).count()
        return Response({'unread': count}, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=None, responses={200: NotificationSerializer})
    @action(detail=True, methods=['post'])
    def read(self, request, pk=None):
        notification = self.get_object()
        if notification.read_at is None:
            notification.read_at = timezone.now()
            notification.save(update_fields=['read_at'])
        return Response(NotificationSerializer(notification).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=None)
    @action(detail=False, methods=['post'])
    def read_all(self, request):
        self.get_queryset().filter(read_at__isnull=True).update(read_at=timezone.now())
        return Response({'unread': 0}, status=status.HTTP_200_OK)


class MessageViewSet(ReadOnlyModelViewSet):
    serializer_class = OutboxMessageSerializer
    permission_classes = [IsStaff]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['status', 'branch']

    def get_queryset(self):
        if is_schema_view(self):
            return OutboxMessage.objects.none()
        queryset = OutboxMessage.objects.select_related('notification__patient', 'branch')
        user = self.request.user
        if not user.is_superuser and user.role != User.ADMIN and user.branch_id:
            queryset = queryset.filter(Q(branch_id=user.branch_id) | Q(branch__isnull=True))
        return queryset

    @swagger_auto_schema(request_body=None, responses={200: OutboxMessageSerializer})
    @action(detail=True, methods=['post'])
    def retry(self, request, pk=None):
        message = self.get_object()
        if message.status != OutboxMessage.SENT:
            OutboxMessage.objects.filter(pk=message.pk).update(
                status=OutboxMessage.PENDING,
                attempts=0,
                next_attempt_at=timezone.now(),
            )
            NotificationService.deliver(message.pk)
            message.refresh_from_db(fields=['status', 'attempts', 'next_attempt_at', 'last_error', 'sent_at'])
        return Response(OutboxMessageSerializer(message).data, status=status.HTTP_200_OK)
