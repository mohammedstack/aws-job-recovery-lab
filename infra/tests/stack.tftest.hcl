mock_provider "aws" {}

override_resource {
  target = aws_iam_role.worker
  values = { arn = "arn:aws:iam::123456789012:role/aws-job-recovery-lab-worker" }
}

override_resource {
  target = aws_lambda_function.worker
  values = { arn = "arn:aws:lambda:eu-central-1:123456789012:function:aws-job-recovery-lab-worker" }
}

override_resource {
  target = aws_sqs_queue.jobs
  values = {
    arn = "arn:aws:sqs:eu-central-1:123456789012:aws-job-recovery-lab-jobs"
    url = "https://sqs.eu-central-1.amazonaws.com/123456789012/aws-job-recovery-lab-jobs"
  }
}

override_resource {
  target = aws_sqs_queue.dlq
  values = {
    arn = "arn:aws:sqs:eu-central-1:123456789012:aws-job-recovery-lab-dlq"
    url = "https://sqs.eu-central-1.amazonaws.com/123456789012/aws-job-recovery-lab-dlq"
  }
}

run "recovery_stack" {
  command = apply

  variables {
    demo_fail_jobs = true
  }

  assert {
    condition = (
      aws_lambda_event_source_mapping.jobs.event_source_arn == aws_sqs_queue.jobs.arn &&
      contains(aws_lambda_event_source_mapping.jobs.function_response_types, "ReportBatchItemFailures")
    )
    error_message = "The worker must read the source queue with partial batch responses enabled."
  }

  assert {
    condition = (
      jsondecode(aws_sqs_queue_redrive_policy.jobs.redrive_policy).deadLetterTargetArn == aws_sqs_queue.dlq.arn &&
      aws_sqs_queue.jobs.visibility_timeout_seconds >= 6 * aws_lambda_function.worker.timeout
    )
    error_message = "The source queue needs the dead-letter target and time for retries."
  }

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.dlq.dimensions.QueueName == aws_sqs_queue.dlq.name &&
      aws_cloudwatch_metric_alarm.dlq.metric_name == "ApproximateNumberOfMessagesVisible"
    )
    error_message = "The alarm must detect visible messages in the dead-letter queue."
  }

  assert {
    condition     = aws_lambda_function.worker.environment[0].variables.FAIL_DEMO_JOBS == "true"
    error_message = "The fault switch must be passed to the worker."
  }
}
