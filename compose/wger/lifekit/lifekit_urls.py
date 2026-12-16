"""wger's URLs plus POST /api/v2/lifekit-ingredient/.

wger 2.7 logs food only against a row of its ingredient table and serves that
table read-only (REST and PowerSync alike), so Kit could not log a food wger
has never seen. The endpoint only creates, and asks for the permission wger's
own "add ingredient" page asks for. There is no update on purpose: diary rows
take their values from the ingredient, so editing one rewrites past days.
"""

from django.urls import path
from rest_framework import generics, permissions, serializers
from rest_framework.authentication import TokenAuthentication
from wger.core.models import Language
from wger.nutrition.models import Ingredient
from wger.urls import *  # noqa: F401,F403
from wger.urls import urlpatterns as wger_urlpatterns

SOURCE_NAME = "lifekit"


class MayAddIngredient(permissions.BasePermission):
    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.has_perm("nutrition.add_ingredient")
        )


class LifekitIngredientSerializer(serializers.ModelSerializer):
    class Meta:
        model = Ingredient
        fields = (
            "id",
            "name",
            "energy",
            "protein",
            "carbohydrates",
            "carbohydrates_sugar",
            "fat",
            "fat_saturated",
            "fiber",
            "sodium",
        )


class LifekitIngredientCreate(generics.CreateAPIView):
    serializer_class = LifekitIngredientSerializer
    authentication_classes = (TokenAuthentication,)
    permission_classes = (MayAddIngredient,)
    throttle_classes = ()

    def perform_create(self, serializer):
        serializer.save(
            language=Language.objects.get(short_name="en"), source_name=SOURCE_NAME
        )


urlpatterns = [
    path("api/v2/lifekit-ingredient/", LifekitIngredientCreate.as_view()),
    *wger_urlpatterns,
]
