from django.urls import path

from . import views

app_name = "workers"

urlpatterns = [
    # Who is trained and who has been paid, for ?opportunity_id= or every partner of ?program_id=.
    path("training-and-pay/", views.TrainingAndPayView.as_view(), name="training_and_pay"),
    # One Connect Worker: profile, memberships, timeline, facts, staff notes, coverage.
    path("<str:username>/", views.WorkerPageView.as_view(), name="worker"),
]
