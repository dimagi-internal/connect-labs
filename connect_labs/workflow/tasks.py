"""
Celery tasks for workflow job execution.

Provides async job execution for workflows with:
- Multi-stage support (pipeline + processing)
- Incremental result persistence
- Progress streaming via SSE
- Job handler registry for different job types
"""

import logging
import time
from datetime import datetime

from django.utils import timezone as dj_timezone

from config import celery_app
from connect_labs.utils.celery import set_task_progress
from connect_labs.workflow.job_state import worker_identity

logger = logging.getLogger(__name__)


# =============================================================================
# Job Handler Registry
# =============================================================================

JOB_HANDLERS = {}


def register_job_handler(job_type: str):
    """
    Decorator to register a job handler.

    Usage:
        @register_job_handler("scale_validation")
        def handle_scale_validation_job(job_config, access_token, progress_callback):
            ...
    """

    def decorator(func):
        JOB_HANDLERS[job_type] = func
        return func

    return decorator


# =============================================================================
# State Management Helpers
# =============================================================================


def _create_mock_request(access_token: str, opportunity_id: int = None, program_id: int = None):
    """Create mock request object for data access in Celery task.

    Exactly one of opportunity_id / program_id is set: a program-owned run is
    program-scoped (no owning opp), an opp-owned run is opp-scoped. Only the
    present scope is written into labs_context so a program-scoped DAO isn't
    accidentally seeded with a null opportunity_id.
    """
    import time

    class MockRequest:
        def __init__(self, access_token, opportunity_id, program_id):
            self.session = {
                "labs_oauth": {
                    "access_token": access_token,
                    "expires_at": time.time() + 3600,
                }
            }
            self.labs_context = {}
            if opportunity_id is not None:
                self.labs_context["opportunity_id"] = opportunity_id
            if program_id is not None:
                self.labs_context["program_id"] = program_id
            self.user = None
            # Mock GET/POST query dicts for pipeline execution
            self.GET = {}
            self.POST = {}

    return MockRequest(access_token, opportunity_id, program_id)


def _update_job_state(
    run_id: int, access_token: str, opportunity_id: int, job_state_updates: dict, program_id: int = None
):
    """
    Update job metadata in workflow run state.

    State path: instance.state.active_job
    """
    from connect_labs.workflow.data_access import WorkflowDataAccess

    try:
        mock_request = _create_mock_request(access_token, opportunity_id, program_id)
        data_access = WorkflowDataAccess(
            request=mock_request,
            access_token=access_token,
            opportunity_id=opportunity_id,
            program_id=program_id,
        )

        # Get current run
        run = data_access.get_run(run_id)
        if not run:
            logger.error(f"Run {run_id} not found, cannot update job state")
            data_access.close()
            return

        # Get current active_job state
        current_state = run.data.get("state", {})
        current_job = current_state.get("active_job", {})

        # Merge updates
        updated_job = {**current_job, **job_state_updates}

        # Pass the record we ALREADY fetched three lines up. Without `run=`,
        # update_run_state re-fetches it over HTTP (workflow/data_access.py) --
        # so every progress tick made two GETs of the same record microseconds
        # apart, plus the POST. Measured 2026-08-26 on one 5h15m job: 10,737
        # workflow_run GETs against 5,902 writes, the 2:1 ratio being exactly
        # this duplicate.
        data_access.update_run_state(run_id, {"active_job": updated_job}, run=run)
        data_access.close()

    except Exception as e:
        logger.error(f"Failed to update job state for run {run_id}: {e}", exc_info=True)


def _save_item_result(run_id: int, access_token: str, opportunity_id: int, item_result: dict, program_id: int = None):
    """
    Save individual item result to workflow run state.

    State path: instance.state.validation_results[item_id]
    """
    from connect_labs.workflow.data_access import WorkflowDataAccess

    try:
        mock_request = _create_mock_request(access_token, opportunity_id, program_id)
        data_access = WorkflowDataAccess(
            request=mock_request,
            access_token=access_token,
            opportunity_id=opportunity_id,
            program_id=program_id,
        )

        # Get current run
        run = data_access.get_run(run_id)
        if not run:
            logger.error(f"Run {run_id} not found, cannot save item result")
            data_access.close()
            return

        # Get current validation_results
        current_state = run.data.get("state", {})
        validation_results = current_state.get("validation_results", {})

        # Add this result
        item_id = str(item_result.get("id", "unknown"))
        validation_results[item_id] = item_result

        # Update run state
        data_access.update_run_state(run_id, {"validation_results": validation_results})
        data_access.close()

    except Exception as e:
        logger.error(f"Failed to save item result for run {run_id}: {e}", exc_info=True)


# =============================================================================
# Main Job Execution Task
# =============================================================================


@celery_app.task(bind=True)
def run_workflow_job(
    self,
    job_config: dict,
    access_token: str,
    run_id: int,
    opportunity_id: int = None,
    program_id: int = None,
) -> dict:
    """
    Execute a multi-stage workflow job asynchronously.

    Stage 1 (optional): Execute pipeline to fetch/process data
    Stage 2: Run job handler (API calls, validation, etc.)

    Results are saved incrementally to workflow run state.
    Progress can be streamed via SSE endpoint.

    Scope: exactly one of ``opportunity_id`` / ``program_id`` is set. An
    opp-owned run is opp-scoped; a PROGRAM-owned run (program FK, no owning
    opportunity) is program-scoped, so its run/state reads go through a
    program-scoped ``WorkflowDataAccess``. The resolved scope is threaded into
    ``job_config`` so the registered handler receives it.

    Args:
        job_config: Job configuration dict
        access_token: OAuth token for API calls
        run_id: Workflow run ID to save results to
        opportunity_id: Owning opportunity ID (opp-owned runs)
        program_id: Owning program ID (program-owned runs)

    Returns:
        Job results dict
    """
    job_type = job_config.get("job_type")
    handler = JOB_HANDLERS.get(job_type)

    if not handler:
        error_msg = f"Unknown job type: {job_type}"
        logger.error(error_msg)
        raise ValueError(error_msg)

    # Server-side multi-pipeline fetch path (preferred for templates whose
    # pipelines produce large result sets — avoids the FE → BE round trip
    # of all pipeline rows). When the FE sets server_fetch_pipelines=True
    # we resolve the run's workflow definition_id, then fetch every
    # pipeline alias defined on that workflow via WorkflowDataAccess. The
    # job handler then sees the same job_config["pipeline_data"] shape
    # whether it came from the FE or the server.
    #
    # Why this matters: MBW V2 on a 85k-visit opportunity produced a
    # 65 MB POST body that exceeded labs prod's 50 MB upload limit. Even
    # raised, the cost of round-tripping pipeline rows through the
    # browser is wasteful when the BE just generated them moments ago
    # for the same SSE pipeline stream.
    # Program-scoped jobs (e.g. program_audit_generate) carry no owning opp and
    # don't server-fetch pipelines; the fetch below needs an opportunity, so
    # guard it on opportunity_id being present.
    if job_config.get("server_fetch_pipelines") and not job_config.get("pipeline_data") and opportunity_id:
        from connect_labs.workflow.data_access import WorkflowDataAccess

        mock_request = _create_mock_request(access_token, opportunity_id)
        wf_access = WorkflowDataAccess(request=mock_request)
        try:
            run = wf_access.get_run(run_id)
            if run and run.definition_id:
                logger.info(
                    f"[WorkflowJob] server_fetch_pipelines=True: loading pipelines for "
                    f"definition {run.definition_id} (run {run_id}, opp {opportunity_id})"
                )
                job_config["pipeline_data"] = wf_access.get_pipeline_data(run.definition_id, opportunity_id)
                aliases = list(job_config["pipeline_data"].keys())
                row_counts = {a: len(job_config["pipeline_data"][a].get("rows", [])) for a in aliases}
                logger.info(f"[WorkflowJob] Server-side pipeline fetch complete: {row_counts}")
            else:
                logger.warning(
                    f"[WorkflowJob] server_fetch_pipelines=True but run {run_id} has no "
                    f"definition_id; falling through to legacy paths"
                )
        finally:
            wf_access.close()

    # Check if records are passed directly from UI (preferred - allows filtering)
    records = job_config.get("records", [])
    records_from_ui = len(records) > 0

    # Only need pipeline stage if records not provided
    pipeline_source = job_config.get("pipeline_source", {})
    needs_pipeline_stage = not records_from_ui and bool(pipeline_source.get("pipeline_id"))
    total_stages = 2 if needs_pipeline_stage else 1

    logger.info(
        f"[WorkflowJob] Starting job: type={job_type}, run={run_id}, "
        f"records_from_ui={len(records) if records_from_ui else 'no'}, stages={total_stages}"
    )

    # Initialize job state
    _worker_id, _worker_boot_at = worker_identity()
    _update_job_state(
        run_id,
        access_token,
        opportunity_id,
        {
            "job_id": self.request.id,
            "job_type": job_type,
            "status": "running",
            "started_at": datetime.now().isoformat(),
            # _update_job_state MERGES onto whatever active_job already holds
            # (workflow/tasks.py:_update_job_state) -- without resetting
            # updated_at here too, a fresh job on a run whose PREVIOUS job's
            # heartbeat went stale hours ago would inherit that stale
            # timestamp, and active_job_age_seconds (workflow/views.py) prefers
            # updated_at over the (correctly fresh) started_at -- reporting a
            # brand-new job as an immediate zombie.
            "updated_at": datetime.now().isoformat(),
            "current_stage": 1,
            "total_stages": total_stages,
            "stage_name": "Loading pipeline data" if needs_pipeline_stage else "Processing",
            "processed": 0,
            "total": 0,
            # Which process is running this. Lets the stale-run sweep tell a
            # job whose worker was killed under it (a deploy cutover -- routine,
            # and not the run's fault) from one that hung inside a process that
            # is still alive. See job_state.job_died_with_its_worker.
            "worker_id": _worker_id,
            "worker_boot_at": _worker_boot_at,
        },
        program_id=program_id,
    )

    # =========================================================================
    # STAGE 1: Pipeline Execution (only if records not provided by UI)
    # =========================================================================
    if needs_pipeline_stage:
        pipeline_id = pipeline_source["pipeline_id"]
        logger.info(f"[WorkflowJob] Stage 1: Executing pipeline {pipeline_id}")

        def pipeline_progress(message: str):
            """Stream pipeline progress."""
            stage_msg = f"Stage 1/{total_stages}: {message}"
            set_task_progress(
                self,
                stage_msg,
                current_stage=1,
                total_stages=total_stages,
                stage_name="Loading pipeline data",
            )

        pipeline_progress("Connecting to data source...")

        try:
            from connect_labs.workflow.data_access import PipelineDataAccess

            mock_request = _create_mock_request(access_token, opportunity_id, program_id)
            pipeline_access = PipelineDataAccess(
                request=mock_request,
                access_token=access_token,
                opportunity_id=opportunity_id,
            )

            result = pipeline_access.execute_pipeline(pipeline_id, opportunity_id)
            records = result.get("rows", [])
            pipeline_access.close()

            pipeline_progress(f"Loaded {len(records)} records")
            logger.info(f"[WorkflowJob] Pipeline loaded {len(records)} records")

            # Save pipeline data to state
            _update_job_state(
                run_id,
                access_token,
                opportunity_id,
                {
                    "pipeline_loaded": True,
                    "pipeline_record_count": len(records),
                },
                program_id=program_id,
            )

        except Exception as e:
            logger.error(f"[WorkflowJob] Pipeline execution failed: {e}", exc_info=True)
            _update_job_state(
                run_id,
                access_token,
                opportunity_id,
                {
                    "status": "failed",
                    "error": f"Pipeline error: {e}",
                    "failed_at": datetime.now().isoformat(),
                },
                program_id=program_id,
            )
            raise
    elif records_from_ui:
        logger.info(f"[WorkflowJob] Using {len(records)} records from UI (skipping pipeline stage)")

    # =========================================================================
    # STAGE 2: Processing (API calls, validation, etc.)
    # Note: If records came from UI, this is actually Stage 1 (single stage job)
    # =========================================================================
    processing_stage = 2 if needs_pipeline_stage else 1
    total = len(records)

    logger.info(f"[WorkflowJob] Stage {processing_stage}: Processing {total} records")

    _update_job_state(
        run_id,
        access_token,
        opportunity_id,
        {
            "current_stage": processing_stage,
            "stage_name": "Processing",
            "processed": 0,
            "total": total,
        },
        program_id=program_id,
    )

    # The heartbeat is a HEARTBEAT, not a ledger: nothing reads `processed`
    # between ticks, and the only consumer with a deadline is staleness
    # detection. So write it on an interval rather than on every item.
    #
    # Why this matters: the audit handlers call back PER IMAGE, and each call
    # was a full read-modify-write of the whole workflow_run record across the
    # network to production Connect. One 5h15m job (2026-08-26, 4,896 images)
    # spent ~42 minutes on 10,737 GETs + 5,902 POSTs maintaining a counter.
    #
    # 15s is chosen against the consumer, not by feel. `job_state.py` resumes a
    # job only after it has been quiet for WORKER_GONE_GRACE_SECONDS (300s) AND
    # its worker is confirmed gone, with JOB_STALE_SECONDS at 45 minutes. A 15s
    # floor keeps a 20x margin on the tighter of those, while collapsing a
    # once-per-image write into roughly four per minute.
    #
    # Two writes are never skipped: the FIRST tick (so the UI gets a real
    # total promptly rather than the zero seeded above) and the LAST one
    # (processed >= total), so the finished count is exact rather than
    # whatever the final interval happened to catch. Terminal status writes
    # are separate _update_job_state calls outside this callback and are
    # unaffected.
    HEARTBEAT_MIN_INTERVAL_S = 15.0
    _last_heartbeat = [0.0]

    def progress_callback(
        message: str,
        processed: int = 0,
        total: int = 0,
        item_result: dict | None = None,
    ):
        """Progress callback for job handlers."""
        stage_msg = f"Stage {processing_stage}/{total_stages}: {message}"
        extra_meta = {
            "current_stage": processing_stage,
            "total_stages": total_stages,
            "stage_name": "Processing",
            "processed": processed,
            "total": total,
        }

        if item_result:
            extra_meta["item_result"] = item_result

        # Celery-local and cheap (no network), so it stays on every tick --
        # this is what /api/audit/task/<id>/status/ streams to the browser.
        set_task_progress(self, stage_msg, **extra_meta)

        now = time.monotonic()
        is_first = _last_heartbeat[0] == 0.0
        is_last = total and processed >= total
        if not (is_first or is_last) and now - _last_heartbeat[0] < HEARTBEAT_MIN_INTERVAL_S:
            if item_result:
                _save_item_result(run_id, access_token, opportunity_id, item_result, program_id=program_id)
            return
        _last_heartbeat[0] = now

        # Update job state with progress. updated_at is the heartbeat
        # connect_labs.workflow.views.active_job_age_seconds reads for
        # staleness -- refreshing it on every tick means a job that's still
        # genuinely working (even one whose handler fans out into other Celery
        # calls, like weekly_dual_track_audit_create's per-track
        # run_audit_creation) never falsely reads as dead just for running
        # longer than the staleness window.
        _update_job_state(
            run_id,
            access_token,
            opportunity_id,
            {
                "processed": processed,
                "total": total,
                # Naive, matching started_at/completed_at/failed_at below --
                # active_job_age_seconds (connect_labs/workflow/views.py)
                # subtracts this against another naive datetime.now(); mixing
                # in an aware timestamp here would raise there and silently
                # disable staleness detection (age becomes None).
                "updated_at": datetime.now().isoformat(),
            },
            program_id=program_id,
        )

        # Save individual item result
        if item_result:
            _save_item_result(run_id, access_token, opportunity_id, item_result, program_id=program_id)

    try:
        # Thread the resolved owning scope into job_config so the handler reads
        # it (handlers read job_config.get("opportunity_id") / "program_id").
        job_config["records"] = records
        job_config["opportunity_id"] = opportunity_id
        job_config["program_id"] = program_id
        # This task's own fresh, single-use id -- the same one start_job_api
        # returned to the browser and cancel_job_api's URL targets. Handlers
        # that invoke another task via .apply() *inside* this one (e.g.
        # weekly_dual_track_audit_create -> run_audit_creation) need it for
        # cooperative cancellation, since the nested .apply() call gets its
        # own throwaway id that nothing outside this process ever learns.
        job_config["_task_id"] = self.request.id
        results = handler(job_config, access_token, progress_callback)

        # Mark complete
        _update_job_state(
            run_id,
            access_token,
            opportunity_id,
            {
                "status": "completed",
                "completed_at": datetime.now().isoformat(),
                "summary": {
                    "successful": results.get("successful", 0),
                    "failed": results.get("failed", 0),
                },
            },
            program_id=program_id,
        )

        logger.info(
            f"[WorkflowJob] Job complete: {results.get('successful', 0)} successful, "
            f"{results.get('failed', 0)} failed"
        )

        return results

    except Exception as e:
        logger.error(f"[WorkflowJob] Job failed: {e}", exc_info=True)
        _update_job_state(
            run_id,
            access_token,
            opportunity_id,
            {
                "status": "failed",
                "error": str(e),
                "failed_at": datetime.now().isoformat(),
            },
            program_id=program_id,
        )
        raise


# =============================================================================
# Job Handlers
# =============================================================================


def _fetch_image_from_connect(access_token: str, opportunity_id: int, blob_id: str) -> bytes:
    """
    Fetch image bytes from Connect API.

    Uses the same endpoint pattern as AuditDataAccess.download_image_from_connect.

    Args:
        access_token: OAuth token for Connect API
        opportunity_id: Opportunity ID for image context
        blob_id: Blob ID of the image

    Returns:
        Image bytes

    Raises:
        Exception: If image fetch fails
    """
    import httpx
    from django.conf import settings

    production_url = settings.CONNECT_PRODUCTION_URL.rstrip("/")
    url = f"{production_url}/export/opportunity/{opportunity_id}/image/"

    logger.info(f"[ImageFetch] Fetching image blob_id={blob_id} from opportunity={opportunity_id}")
    logger.debug(f"[ImageFetch] URL: {url}")

    try:
        with httpx.Client(
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=120.0,  # Match AuditDataAccess timeout
        ) as client:
            response = client.get(
                url,
                params={"blob_id": blob_id},
            )

            if response.status_code == 401:
                logger.error("[ImageFetch] Authentication failed (401) - token may be expired")
                raise Exception("Authentication failed - OAuth token may have expired")

            if response.status_code == 404:
                logger.error(f"[ImageFetch] Image not found (404) - blob_id={blob_id}")
                raise Exception(f"Image not found: blob_id={blob_id}")

            response.raise_for_status()

            content_length = len(response.content)
            logger.info(f"[ImageFetch] Successfully fetched image: {content_length} bytes")

            return response.content

    except httpx.TimeoutException as e:
        logger.error(f"[ImageFetch] Timeout fetching image blob_id={blob_id}: {e}")
        raise Exception(f"Timeout fetching image: {e}")
    except httpx.HTTPStatusError as e:
        logger.error(f"[ImageFetch] HTTP error {e.response.status_code} fetching image: {e}")
        raise Exception(f"HTTP error {e.response.status_code}: {e.response.text[:200]}")
    except Exception as e:
        logger.error(f"[ImageFetch] Unexpected error fetching image blob_id={blob_id}: {e}", exc_info=True)
        raise


def _get_blob_id_from_images(record: dict, image_filename: str) -> str | None:
    """
    Look up the actual blob_id (UUID) from the images array by matching filename.

    The form field contains the filename (e.g., "1769423067340.jpg"), but the
    API needs the blob_id UUID. The images array contains both.

    Args:
        record: Record dict that should contain an 'images' array
        image_filename: The filename to look up

    Returns:
        The blob_id UUID if found, or None
    """
    images = record.get("images", [])
    if not images or not image_filename:
        return None

    # Handle case where images might be a single dict instead of list
    if isinstance(images, dict):
        images = [images]

    for image in images:
        if isinstance(image, dict):
            if image.get("name") == image_filename:
                return image.get("blob_id")

    # If no exact match, try partial match (filename might not include path)
    filename_only = image_filename.split("/")[-1] if "/" in image_filename else image_filename
    for image in images:
        if isinstance(image, dict):
            img_name = image.get("name", "")
            if img_name == filename_only or img_name.endswith(filename_only):
                return image.get("blob_id")

    return None


@register_job_handler("scale_validation")
def handle_scale_validation_job(job_config: dict, access_token: str, progress_callback) -> dict:
    """
    Handle scale validation job - validate weight readings for multiple records.

    Uses ScaleValidationClient to validate that user-entered weight readings
    match what's shown in scale images.

    Args:
        job_config: Job configuration with params and records
        access_token: OAuth token for fetching images
        progress_callback: Callback for progress updates

    Returns:
        Results dict with successful/failed counts and item details
    """
    from connect_labs.labs.ai_review_agents.agents.scale_validation import (
        ScaleValidationAgent as ScaleValidationClient,
    )
    from connect_labs.labs.ai_review_agents.agents.scale_validation import ScaleValidationError

    params = job_config.get("params", {})
    image_filename_field = params.get("image_field", "scale_image_filename")
    reading_field = params.get("reading_field", "weight_reading")
    opportunity_id = job_config.get("opportunity_id")
    records = job_config.get("records", [])
    total = len(records)

    logger.info(f"[ScaleValidation] Processing {total} records for opportunity {opportunity_id}")

    if not opportunity_id:
        raise ValueError("opportunity_id required in job_config for scale validation")

    results = {
        "successful": 0,
        "failed": 0,
        "skipped": 0,
        "items": [],
        "errors": [],
    }

    with ScaleValidationClient() as validator:
        for i, record in enumerate(records):
            # Try multiple ID fields - pipeline data may use various field names
            record_id = (
                record.get("id")
                or record.get("visit_id")
                or record.get("beneficiary_case_id")
                or record.get("entity_id")
                or str(i)
            )

            try:
                # Get filename from form field, then look up actual blob_id UUID
                image_filename = record.get(image_filename_field)
                blob_id = _get_blob_id_from_images(record, image_filename) if image_filename else None
                reading = str(record.get(reading_field, ""))

                if not image_filename or not reading:
                    item_result = {
                        "id": record_id,
                        "status": "skipped",
                        "reason": "Missing image filename or weight reading",
                    }
                    results["items"].append(item_result)
                    results["skipped"] += 1

                    progress_callback(
                        f"Validating {i+1}/{total} (skipped)",
                        processed=i + 1,
                        total=total,
                        item_result=item_result,
                    )
                    continue

                if not blob_id:
                    item_result = {
                        "id": record_id,
                        "status": "skipped",
                        "reason": f"Could not find blob_id for image: {image_filename}",
                    }
                    results["items"].append(item_result)
                    results["skipped"] += 1

                    logger.warning(
                        f"[ScaleValidation] No blob_id found for filename '{image_filename}' "
                        f"in record {record_id}. Available images: {record.get('images', [])}"
                    )

                    progress_callback(
                        f"Validating {i+1}/{total} (skipped - no blob_id)",
                        processed=i + 1,
                        total=total,
                        item_result=item_result,
                    )
                    continue

                # Fetch image from Connect API
                image_bytes = _fetch_image_from_connect(access_token, opportunity_id, blob_id)

                # Validate reading against image
                api_result = validator.validate_reading(image_bytes, reading)

                item_result = {
                    "id": record_id,
                    "status": "validated",
                    "match": api_result.get("match"),
                    "reading": reading,
                }
                results["items"].append(item_result)
                results["successful"] += 1

                progress_callback(
                    f"Validating {i+1}/{total}",
                    processed=i + 1,
                    total=total,
                    item_result=item_result,
                )

            except ScaleValidationError as e:
                logger.warning(f"[ScaleValidation] Validation error for {record_id}: {e}")
                item_result = {
                    "id": record_id,
                    "status": "error",
                    "error": str(e),
                }
                results["items"].append(item_result)
                results["errors"].append({"id": record_id, "error": str(e)})
                results["failed"] += 1

                progress_callback(
                    f"Validating {i+1}/{total} (error)",
                    processed=i + 1,
                    total=total,
                    item_result=item_result,
                )

            except Exception as e:
                logger.error(f"[ScaleValidation] Unexpected error for {record_id}: {e}", exc_info=True)
                item_result = {
                    "id": record_id,
                    "status": "error",
                    "error": str(e),
                }
                results["items"].append(item_result)
                results["errors"].append({"id": record_id, "error": str(e)})
                results["failed"] += 1

                progress_callback(
                    f"Validating {i+1}/{total} (error)",
                    processed=i + 1,
                    total=total,
                    item_result=item_result,
                )

    logger.info(
        f"[ScaleValidation] Complete: {results['successful']} successful, "
        f"{results['failed']} failed, {results['skipped']} skipped"
    )

    return results


@register_job_handler("pipeline_only")
def handle_pipeline_only_job(job_config: dict, access_token: str, progress_callback) -> dict:
    """
    Handle pipeline-only job - just execute pipeline and save results.

    This is useful for workflows that only need to load data without
    additional processing.

    Args:
        job_config: Job configuration with pipeline_source
        access_token: OAuth token for API access
        progress_callback: Callback for progress updates

    Returns:
        Results dict with row count
    """
    records = job_config.get("records", [])
    total = len(records)

    progress_callback(f"Loaded {total} records", processed=total, total=total)

    return {
        "successful": total,
        "failed": 0,
        "items": [{"id": i, "status": "loaded"} for i in range(total)],
        "errors": [],
    }


# Import job handler modules to trigger registration
import connect_labs.workflow.job_handlers  # noqa: F401, E402
from connect_labs.labs.connect_tokens import ConnectTokenError, get_valid_access_token  # noqa: E402
from connect_labs.labs.integrations.commcare.cchq_tokens import (  # noqa: E402
    CCHQTokenError,
    cchq_token_or_none,
    get_valid_cchq_access_token,
)
from connect_labs.workflow.data_access import WorkflowDataAccess  # noqa: E402
from connect_labs.workflow.schedules import compute_next_run  # noqa: E402
from connect_labs.workflow.templates import run_default_for_definition  # noqa: E402

# =============================================================================
# Scheduled workflow tasks (see docs/superpowers/specs/2026-07-08-workflow-scheduler-design.md)
# =============================================================================


@celery_app.task
def run_scheduled_workflow(schedule_id: int) -> dict:
    """Execute one WorkflowSchedule's default-run now, recording the outcome.

    Mints a fresh Connect token from the owner's persisted UserConnectToken (never
    stores one). On a dead refresh token the schedule is auto-disabled and marked
    ``auth_expired`` so the admin UI can prompt a re-login; other errors leave the
    schedule enabled to retry next cadence.
    """
    from connect_labs.labs.models import WorkflowSchedule

    try:
        sched = WorkflowSchedule.objects.get(pk=schedule_id)
    except WorkflowSchedule.DoesNotExist:
        return {"status": "gone", "schedule_id": schedule_id}
    if not sched.enabled:
        return {"status": "disabled", "schedule_id": schedule_id}

    try:
        token = get_valid_access_token(sched.owner)
    except ConnectTokenError as e:
        # Base ConnectTokenError covers ALL permanent dead-auth states — no stored
        # UserConnectToken, expired-with-no-refresh-token, and the ConnectReLoginRequired
        # subclass (dead refresh token). Auto-disable + mark auth_expired so the admin UI
        # prompts a re-login; the generic except below stays for transient network errors.
        sched.last_status = WorkflowSchedule.STATUS_AUTH_EXPIRED
        sched.last_error = str(e)[:2000]
        sched.enabled = False
        sched.last_run_at = dj_timezone.now()
        sched.save(update_fields=["last_status", "last_error", "enabled", "last_run_at"])
        return {"status": "auth_expired", "schedule_id": schedule_id}
    except Exception as e:  # noqa: BLE001 — record and stop, do not crash the worker
        sched.last_status = WorkflowSchedule.STATUS_FAILED
        sched.last_error = str(e)[:2000]
        sched.last_run_at = dj_timezone.now()
        sched.save(update_fields=["last_status", "last_error", "last_run_at"])
        return {"status": "failed", "schedule_id": schedule_id}

    # CommCare HQ token is best-effort and OPTIONAL here: most scheduled templates
    # (e.g. weekly_dual_track_audit) only touch Connect-native data and never need
    # one. Only templates whose default-run reads a cchq_forms/cchq_cases pipeline
    # actually consume cchq_access_token; for everyone else it's simply unused. A
    # missing/expired CCHQ token must never block a schedule that doesn't need it,
    # so failures here are logged and swallowed rather than raised — a template
    # that DOES need CCHQ data will surface its own clear CCHQHeadlessError/
    # CCHQAuthError below (caught by the generic except, recorded as STATUS_FAILED)
    # if no token was available.
    try:
        cchq_token = get_valid_cchq_access_token(sched.owner)
    except CCHQTokenError as e:
        logger.info("No usable CommCare HQ token for schedule %s owner %s: %s", schedule_id, sched.owner, e)
        cchq_token = None

    da = None
    try:
        if sched.opportunity_id:
            da = WorkflowDataAccess(access_token=token, opportunity_id=sched.opportunity_id)
        else:
            da = WorkflowDataAccess(access_token=token, program_id=sched.program_id)
        definition = da.get_definition(sched.definition_id)
        if definition is None:
            raise ValueError(f"definition {sched.definition_id} not found")
        result = run_default_for_definition(
            definition,
            access_token=token,
            request=None,
            cchq_access_token=cchq_token,
            # The framework's periodic save fills the cache first: a cold Connect download
            # can outlast the HQ token read above, so its HQ pipelines ask for a current
            # one each (visit_cache.current_cchq_token). The daily FLW reports read HQ after
            # such a download and use it too; other template hooks ignore it (**_).
            cchq_token_provider=(lambda: cchq_token_or_none(sched.owner) or cchq_token) if cchq_token else None,
            cadence=sched.cadence,
            # The schedule's own scope. A program-owned report is invisible to an
            # opp-scoped read, so a hook that reads runs needs to know which it is.
            opportunity_id=sched.opportunity_id,
            program_id=None if sched.opportunity_id else sched.program_id,
        )
        # A hook reports trouble by RETURNING it at least as often as by raising: creator
        # templates audit several opportunities in one run and record a per-opportunity
        # failure rather than abandoning the rest. Discarding the return value marked
        # those runs "OK", so a schedule could fail the same way every night and still
        # look healthy in the admin - defeating the very distinction those hooks take
        # care to draw between "failed", "empty" and "ready".
        sched.last_status = WorkflowSchedule.STATUS_OK
        sched.last_error = ""
        if isinstance(result, dict):
            errors = [str(e) for e in (result.get("errors") or []) if e]
            if result.get("error"):
                errors.insert(0, str(result["error"]))
            if result.get("status") == "failed":
                sched.last_status = WorkflowSchedule.STATUS_FAILED
            elif result.get("status") == "dry_run":
                # A dry run succeeds having created nothing, which is indistinguishable
                # from a healthy run in a green OK pill. Saying so here is what stops a
                # schedule left in dry-run mode looking like it is doing its job. (A
                # distinct last_status would need a migration for one advisory state.)
                errors.append("dry run - reported only, no audits created")
            if errors:
                # Recorded even when the run overall succeeded: "created audits for 4 of
                # 5 opportunities" is a success still worth acting on, and last_error is
                # the only field the admin surfaces it through.
                sched.last_error = "; ".join(errors)[:2000]
        if sched.last_status == WorkflowSchedule.STATUS_OK:
            opened = _open_current_weeks(definition, token, sched, result=result, data_access=da)
            failed = [o for o in opened if o.get("action") == "failed"]
            if failed:
                note = "; ".join(f"could not open this week's run of workflow {o['definition_id']}" for o in failed)
                sched.last_error = "; ".join(x for x in (sched.last_error, note) if x)[:2000]
        logger.info("Scheduled workflow %s finished: %s", schedule_id, result)
    except Exception as e:  # noqa: BLE001
        logger.exception("Scheduled workflow %s failed", schedule_id)
        sched.last_status = WorkflowSchedule.STATUS_FAILED
        sched.last_error = str(e)[:2000]
    finally:
        if da is not None:
            try:
                da.close()
            except Exception:
                pass
        sched.last_run_at = dj_timezone.now()
        sched.save(update_fields=["last_status", "last_error", "last_run_at"])

    return {"status": sched.last_status, "schedule_id": schedule_id}


def _saved_opportunities(definition, sched, result, data_access) -> list[int]:
    """The opportunities a schedule's save reaches: the definition's own list and scope, and -- for a
    programme report, whose own list may be empty -- the opportunities in the run it just saved, which
    is what its hand-down goes by (`hand_down.hand_down_run` reads the run's `byOpp`)."""
    listed = getattr(definition, "opportunity_ids", None)
    opps = [int(o) for o in listed if o] if isinstance(listed, (list, tuple)) else []
    if sched.opportunity_id and int(sched.opportunity_id) not in opps:
        opps.append(int(sched.opportunity_id))
    runs = (result.get("runs") if isinstance(result, dict) else None) or []
    newest = next((r for r in reversed(runs) if isinstance(r, dict) and r.get("run_id")), None)
    if newest is not None and data_access is not None:
        from connect_labs.workflow.hand_down import _state_payload
        from connect_labs.workflow.templates import resolve_snapshot_contract

        try:
            # The same state key its hand-down reads (hand_down.run_hand_down).
            try:
                contract = resolve_snapshot_contract(definition)
                state_key = ((contract.get("snapshot_inputs") or {}).get("state_key")) or "snapshot"
            except Exception:  # noqa: BLE001 -- the default key, as the builder's own
                state_key = "snapshot"
            saved = data_access.get_run(int(newest["run_id"]))
            for row in (_state_payload(saved, state_key).get("byOpp") or []) if saved is not None else []:
                opp = row.get("opp") if isinstance(row, dict) else None
                if opp not in (None, "") and int(opp) not in opps:
                    opps.append(int(opp))
        except Exception:  # noqa: BLE001 -- fall back to the definition's own list
            logger.warning("schedule %s could not read the run it saved", sched.pk, exc_info=True)
    return opps


def _open_current_weeks(definition, token, sched, *, result=None, data_access=None) -> list[dict]:
    """After a clean save: the current week's open run of each opted-in report the save reaches
    (week_runs.py), opened and building. Its own failures are reported, never the save's."""
    from connect_labs.workflow.week_runs import open_current_weeks

    try:
        opportunity_ids = _saved_opportunities(definition, sched, result, data_access)
        opened = open_current_weeks(definition, access_token=token, owner=sched.owner, opportunity_ids=opportunity_ids)
        if opened:
            logger.info("Scheduled workflow %s opened this week's runs: %s", sched.pk, opened)
        return opened
    except Exception as e:  # noqa: BLE001 -- the save stands; the first reader opens the week by hand
        logger.warning("Scheduled workflow %s could not open this week's runs", sched.pk, exc_info=True)
        return [{"action": "failed", "definition_id": int(getattr(definition, "id", 0) or 0), "error": str(e)[:200]}]


@celery_app.task
def run_due_workflow_schedules() -> dict:
    """Beat ticker: dispatch every enabled schedule whose next_run_at has passed.

    Claims each due row by advancing next_run_at BEFORE dispatch (optimistic
    conditional update), so dispatch is at-most-once per window even across beat
    crashes or overlapping ticks.
    """
    from connect_labs.labs.models import WorkflowSchedule

    now = dj_timezone.now()
    due = WorkflowSchedule.objects.filter(enabled=True, next_run_at__lte=now)
    dispatched = 0
    for sched in due:
        # A single unschedulable row must not take the tick down with it. The
        # interval cadence reaches compute_next_run's ValueError through a
        # NULLABLE column (interval_hours), so a row written outside the API's
        # validation -- shell, admin, a data migration -- is enough. Unhandled,
        # that aborts the loop and every OTHER due schedule silently stops
        # firing, every 15 minutes, with only a traceback as the signal.
        try:
            next_at = compute_next_run(
                sched.cadence,
                sched.hour,
                sched.day_of_week,
                sched.day_of_month,
                now,
                interval_hours=sched.interval_hours,
            )
        except ValueError:
            logger.exception(
                "Skipping unschedulable WorkflowSchedule %s (definition %s, cadence %r, interval_hours %r)",
                sched.pk,
                sched.definition_id,
                sched.cadence,
                sched.interval_hours,
            )
            continue
        # Optimistic claim: advance next_run_at BEFORE dispatch, conditional on it being unchanged.
        # Makes dispatch at-most-once per window even if a prior tick crashed after enqueueing,
        # or two ticks overlap — the loser's UPDATE matches 0 rows and skips. Missing a run on a
        # worker crash is acceptable; double-firing a non-idempotent hook is not.
        claimed = WorkflowSchedule.objects.filter(pk=sched.pk, next_run_at=sched.next_run_at).update(
            next_run_at=next_at
        )
        if claimed:
            run_scheduled_workflow.delay(sched.pk)
            dispatched += 1
    return {"dispatched": dispatched}


# =============================================================================
# Stale-run sweep (see docs/superpowers/specs/2026-08-14-dual-track-audit-resume-design.md)
# =============================================================================

# How many times a run may be resumed for reasons the RUN is accountable for --
# it raised, or it hung -- before being treated as terminally broken. Retrying
# those forever only hides a real defect, so on exhaustion the run is marked
# failed with an explicit reason rather than left looking merely stale.
MAX_RESUME_ATTEMPTS = 3

# Resumes after the worker was killed out from under the job are NOT charged
# against that budget. Every deploy hard-kills every task with no drain
# (deploy-labs.yml), and dual-track batches run for hours, so meeting a deploy
# is a routine hazard of running long -- not evidence the run is broken. A run
# unlucky enough to be interrupted three times would otherwise be condemned for
# something entirely outside itself, which is the opposite of what this budget
# is for. Confirmed in the wild on 2026-08-14: run 13745 was killed twice by
# worker restarts inside one afternoon, each one charging a strike it hadn't
# earned.
#
# Uncharged is not unlimited. This ceiling bounds TOTAL resumes so a run that
# somehow attracts endless restarts still stops, loudly, instead of being
# retried forever; it is set well above any plausible run of bad luck so it
# only ever catches a pathology.
MAX_TOTAL_RESUMES = 25


def _latest_run(data_access, definition_id):
    """Most recently created run for a definition, or None."""
    runs = data_access.list_runs(definition_id=definition_id) or []
    return max(runs, key=lambda r: r.id, default=None)


def _resume_charge(run) -> tuple[bool, str]:
    """Should this resume count against the run's own budget, and why?

    Returns ``(charged, cause)``. A job whose WORKER was killed under it is not
    the run's fault (see MAX_TOTAL_RESUMES), so it resumes for free; anything
    else -- a raised exception, or a hang inside a live process -- is charged.
    """
    from connect_labs.workflow.job_state import job_died_with_its_worker

    active_job = ((getattr(run, "data", None) or {}).get("state") or {}).get("active_job") or {}
    if active_job.get("status") == "failed":
        return True, "job failed"
    if job_died_with_its_worker(active_job):
        return False, "worker restarted under the job (deploy or task replacement)"
    return True, "job stopped responding inside a live worker"


def _resume_eligibility(run) -> tuple[bool, str]:
    """Should this run be resumed? Returns (eligible, reason).

    Eligible when its job died without finishing, in any of the three ways a
    job can die:

    - ``failed`` — it raised, and the handler recorded that. Retrying is still
      right for a transient upstream error, and the attempt budget is what
      stops a permanently-broken run from retrying forever.
    - ``running``, but the process that owned it is GONE (see
      ``job_worker_confirmed_gone``). This is the common case — every deploy
      kills every worker with no drain — and it is a FACT rather than an
      inference, so it needn't wait out the staleness timer. Recovery drops
      from ~55 minutes (45 stale + up to 10 for the next tick) to about one
      tick.
    - ``running`` with no heartbeat for JOB_STALE_SECONDS. The fallback now,
      not the primary signal: it covers a job that hung inside a process that
      is still alive (nothing killed it, so the worker check says nothing to
      begin with), and jobs recorded before workers stamped their identity.

    ``completed`` and ``cancelled`` are deliberate terminal states: a completed
    run has nothing outstanding, and a cancelled one was stopped by a human who
    does not want it continuing behind their back.
    """
    from connect_labs.workflow.job_state import JOB_STALE_SECONDS, active_job_age_seconds, job_worker_confirmed_gone

    state = (getattr(run, "data", None) or {}).get("state") or {}
    active_job = state.get("active_job") or {}
    status = active_job.get("status")

    if not active_job:
        return False, "no job has ever run"
    if active_job.get("resume_exhausted"):
        return False, "resume budget already exhausted"
    if state.get("resume_attempts", 0) >= MAX_RESUME_ATTEMPTS:
        return False, "resume budget exhausted"
    if state.get("resume_total_attempts", 0) >= MAX_TOTAL_RESUMES:
        return False, f"hit the {MAX_TOTAL_RESUMES}-resume ceiling"
    if status == "failed":
        return True, "job failed"
    if status != "running":
        return False, f"job is {status or 'in an unknown state'}"

    age = active_job_age_seconds(active_job)
    if job_worker_confirmed_gone(active_job):
        return True, f"its worker is gone{f' (quiet {int(age // 60)}m)' if age is not None else ''}"
    if age is None:
        return False, "job has no readable heartbeat"
    if age < JOB_STALE_SECONDS:
        return False, "job is still ticking"
    return True, f"no heartbeat for {int(age // 60)}m"


@celery_app.task
def sweep_public_run_shares() -> int:
    """Delete the copied data of public run links past their expiry. A link stops working
    at its expiry whether or not this has run (public_shares.find_usable)."""
    from connect_labs.workflow.public_shares import sweep_expired

    return sweep_expired()


@celery_app.task
def sweep_stale_workflow_runs() -> dict:
    """Beat ticker: find scheduled runs whose job died and resume them.

    Only covers runs created by an enabled WorkflowSchedule, and only for
    templates registered as resumable (see connect_labs.workflow.resumable_runs)
    — a handler that isn't idempotent would duplicate its own work on a re-fire.
    Manually-created runs are out of scope: a human is already at the keyboard
    for those, and the manual resume tool is the entry point for them.

    Each schedule is checked in its own try/except: one broken schedule (a
    deleted definition, an expired token, a flaky read) must never stop the
    others from being swept. Nothing is written on a failed read, so a transient
    error simply means "try again next tick".
    """
    from connect_labs.audit import creation_state
    from connect_labs.labs.models import WorkflowSchedule
    from connect_labs.workflow.data_access import WorkflowDataAccess
    from connect_labs.workflow.resumable_runs import is_resumable

    try:
        # The other work a killed worker loses (audit/creation_state.py). Only logged: a person starts it again.
        creation_state.report_all_lost()
    except Exception:  # noqa: BLE001 -- never the reason a run is not resumed
        logger.exception("could not look for lost audit creations")

    checked = dispatched = 0
    for sched in WorkflowSchedule.objects.filter(enabled=True):
        da = None
        try:
            token = get_valid_access_token(sched.owner)
            da = WorkflowDataAccess(
                access_token=token,
                opportunity_id=sched.opportunity_id,
                program_id=None if sched.opportunity_id else sched.program_id,
            )
            definition = da.get_definition(sched.definition_id)
            if definition is None or not is_resumable(definition.template_type):
                continue

            run = _latest_run(da, sched.definition_id)
            if run is None:
                continue
            checked += 1

            eligible, reason = _resume_eligibility(run)
            if not eligible:
                logger.debug("[ResumeSweep] run %s not eligible: %s", run.id, reason)
                # A run that has run out of resumes must be left in a state that
                # SAYS so. Skipping it silently leaves it reading as "running,
                # just stale" to whoever opens it next -- indistinguishable from
                # a run the sweep is about to rescue.
                if reason.endswith("ceiling") and not (
                    ((run.data.get("state") or {}).get("active_job") or {}).get("resume_exhausted")
                ):
                    _mark_resume_exhausted(
                        sched,
                        run.id,
                        "still incomplete",
                        summary=f"Resumed {MAX_TOTAL_RESUMES} times without finishing",
                    )
                continue

            # Claim BEFORE dispatch by writing the incremented attempt counts:
            # the resumed job's own first heartbeat is what makes the run
            # ineligible on subsequent ticks, and that lands a moment after
            # dispatch, not before it. Writing the claim first means an
            # overlapping tick sees the higher count (and, at a ceiling, stops)
            # instead of dispatching a second resume into the same run.
            prior = run.data.get("state", {}) or {}
            charged, cause = _resume_charge(run)
            attempt = prior.get("resume_attempts", 0) + (1 if charged else 0)
            total = prior.get("resume_total_attempts", 0) + 1
            da.update_run_state(
                run.id,
                {
                    "resume_attempts": attempt,
                    "resume_total_attempts": total,
                    # Recorded so the run itself can answer "why did this keep
                    # restarting?" without a log dig.
                    "resume_last_cause": cause,
                },
            )
            logger.info(
                "[ResumeSweep] resuming run %s (definition %s, %s, resume %d overall): %s -- %s",
                run.id,
                sched.definition_id,
                f"attempt {attempt}/{MAX_RESUME_ATTEMPTS}" if charged else "not charged",
                total,
                reason,
                cause,
            )
            resume_stale_workflow_run.delay(sched.pk, run.id, attempt)
            dispatched += 1
        except Exception:  # noqa: BLE001 — one bad schedule must not stop the sweep
            logger.warning("[ResumeSweep] check failed for schedule %s", sched.pk, exc_info=True)
        finally:
            if da is not None:
                try:
                    da.close()
                except Exception:
                    pass

    return {"checked": checked, "dispatched": dispatched}


@celery_app.task
def resume_stale_workflow_run(schedule_id: int, run_id: int, attempt: int) -> dict:
    """Re-fire one dead run's job, or mark it terminally failed if the attempt
    that just ran was the last one the budget allows.

    Dispatched by the sweep rather than run inline in it, so one long resume
    can't hold up the tick for every other schedule.
    """
    from connect_labs.labs.models import WorkflowSchedule
    from connect_labs.workflow.data_access import WorkflowDataAccess
    from connect_labs.workflow.resumable_runs import resume_handler_for

    try:
        sched = WorkflowSchedule.objects.get(pk=schedule_id)
    except WorkflowSchedule.DoesNotExist:
        return {"status": "gone", "run_id": run_id}

    da = None
    try:
        token = get_valid_access_token(sched.owner)
        da = WorkflowDataAccess(
            access_token=token,
            opportunity_id=sched.opportunity_id,
            program_id=None if sched.opportunity_id else sched.program_id,
        )
        definition = da.get_definition(sched.definition_id)
        run = da.get_run(run_id)
        if definition is None or run is None:
            return {"status": "gone", "run_id": run_id}

        resume = resume_handler_for(definition.template_type)
        if resume is None:
            return {"status": "not_resumable", "run_id": run_id}

        result = resume(definition, run, access_token=token)
        return {"status": "resumed", "run_id": run_id, "attempt": attempt, **(result or {})}
    except Exception as e:  # noqa: BLE001 — recorded on the run, not raised into the worker
        logger.warning("[ResumeSweep] resume failed for run %s (attempt %d)", run_id, attempt, exc_info=True)
        if attempt >= MAX_RESUME_ATTEMPTS:
            _mark_resume_exhausted(sched, run_id, str(e))
        return {"status": "failed", "run_id": run_id, "attempt": attempt, "error": str(e)}
    finally:
        if da is not None:
            try:
                da.close()
            except Exception:
                pass


def _mark_resume_exhausted(sched, run_id: int, error: str, *, summary: str | None = None) -> None:
    """Stamp a run as terminally failed once automatic recovery gives up.

    Without this the run keeps reading as "stale, running" forever: the sweep
    would skip it on the budget check but a human opening the page would see a
    job that still looks like it might be going. ``resume_exhausted`` also lets
    the sweep skip it on every future tick without a second, age-based rule.
    """
    try:
        token = get_valid_access_token(sched.owner)
        _update_job_state(
            run_id,
            token,
            sched.opportunity_id,
            {
                "status": "failed",
                "resume_exhausted": True,
                "error": (
                    f"{summary or f'Exhausted {MAX_RESUME_ATTEMPTS} automatic resume attempts'}; "
                    f"still incomplete — manual investigation needed. Last error: {error}"
                )[:2000],
            },
            program_id=None if sched.opportunity_id else sched.program_id,
        )
    except Exception:  # noqa: BLE001
        logger.warning("[ResumeSweep] could not mark run %s resume-exhausted", run_id, exc_info=True)


@celery_app.task
def hand_down_task(
    access_token: str,
    *,
    workflow_id: int,
    run_id: int | None = None,
    opportunity_id: int | None = None,
    program_id: int | None = None,
) -> dict:
    """Hand a saved programme run -- or its whole history -- down to opportunity reports.

    See `connect_labs/workflow/hand_down.py`. Queued by a save, a history rebuild, and
    the `workflow_hand_down` MCP tool; off the request thread because it writes one
    run per opportunity, per week.
    """
    from connect_labs.workflow.hand_down import run_hand_down

    report = run_hand_down(
        access_token,
        workflow_id=workflow_id,
        run_id=run_id,
        opportunity_id=opportunity_id,
        program_id=program_id,
    )
    logger.info("hand-down (workflow %s, run %s): %s", workflow_id, run_id, report)
    return report


@celery_app.task(bind=True, acks_late=True, max_retries=0)
def execute_workflow_action(self, execution_id: int):
    """Carry out a confirmed workflow action (workflow/actions.py).

    Runs as the person the action was confirmed by, from their stored Connect and
    OCS tokens -- no browser involved -- and records each worker as it goes, so a
    redelivered task resumes rather than repeats.
    """
    from connect_labs.workflow.actions import execute

    execute(execution_id)


@celery_app.task(acks_late=False, max_retries=0)
def warm_visit_cache(
    access_token: str,
    *,
    definition_id: int,
    owner_opportunity_id: int,
    scope: dict,
    only: int | None = None,
    user_id: int | None = None,
    claim: str | None = None,
    then_build: dict | None = None,
) -> dict:
    """Fill a workflow's visit cache for a reader polling on a 202 (cache_warm.py).
    With `then_build`, the preview build to queue once it has filled (preview_build.build_after_fill).

    Not retried and not redelivered: a worker lost mid-walk loses its claim within
    minutes, and the reader's next poll queues a new one.
    """
    from connect_labs.workflow.visit_cache import warm_visit_cache_in_background

    return warm_visit_cache_in_background(
        access_token,
        definition_id=definition_id,
        owner_opportunity_id=owner_opportunity_id,
        scope=scope,
        only=only,
        user_id=user_id,
        claim=claim,
        then_build=then_build,
    )


@celery_app.task(acks_late=False, max_retries=0)
def warm_pipelines(access_token: str, **kwargs) -> dict:
    """Fill a workflow's pipelines for a reader polling on a 202 (cache_warm.py).

    `pipeline_reads.fill_pipelines` has the arguments, the work and its gates. Not
    retried and not redelivered: a worker lost mid-walk loses its claim within minutes,
    and the reader's next poll queues a new one.
    """
    from connect_labs.workflow.pipeline_reads import fill_pipelines

    return fill_pipelines(access_token, **kwargs)


@celery_app.task(acks_late=False, max_retries=0, soft_time_limit=900, time_limit=960)
def build_preview_snapshot(access_token: str, **kwargs) -> dict:
    """Build a live run's preview on a worker and keep it (preview_build.py).

    Queued by the preview endpoint for a report with `config.preview_on_worker`. Not
    retried and not redelivered: a worker lost mid-build loses its claim within minutes,
    and the reader's next poll queues a new one. The limits are generous: the same build
    took about 50 s on a worker for MBW (history_rebuild, 1 Dec 2026), and a stuck one
    must not hold a worker slot for good.
    """
    from connect_labs.workflow.preview_build import build_and_keep

    return build_and_keep(access_token, **kwargs)
