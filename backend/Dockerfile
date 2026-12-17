# ─── Xenon — Multi-Lambda Control Plane Container Image (Python 3.13) ─────────
# Supports overriding CMD per Lambda function via SAM ImageConfig.Command or ECR
# e.g.:
#   lambdas.auth_owner_lambda.lambda_handler
#   lambdas.servers_lambda.lambda_handler
#   lambdas.pipelines_lambda.lambda_handler
#   lambdas.workflows_lambda.lambda_handler
#   lambdas.ai_doctor_lambda.lambda_handler
#   lambdas.logs_lambda.lambda_handler
#   lambdas.metrics_cost_lambda.lambda_handler
#   lambdas.settings_lambda.lambda_handler
# ─────────────────────────────────────────────────────────────────────────────

FROM public.ecr.aws/lambda/python:3.13

COPY requirements.txt ${LAMBDA_TASK_ROOT}/
RUN pip install --no-cache-dir -r ${LAMBDA_TASK_ROOT}/requirements.txt

COPY main.py              ${LAMBDA_TASK_ROOT}/
COPY lambdas/             ${LAMBDA_TASK_ROOT}/lambdas/
COPY models/              ${LAMBDA_TASK_ROOT}/models/
COPY services/            ${LAMBDA_TASK_ROOT}/services/
COPY routers/             ${LAMBDA_TASK_ROOT}/routers/
COPY middleware/          ${LAMBDA_TASK_ROOT}/middleware/
COPY frontend/            ${LAMBDA_TASK_ROOT}/frontend/

CMD ["main.lambda_handler"]
