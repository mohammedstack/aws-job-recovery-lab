output "aws_region" {
  value = var.aws_region
}

output "input_bucket" {
  value = aws_s3_bucket.input.id
}

output "jobs_queue_url" {
  value = aws_sqs_queue.jobs.url
}

output "jobs_queue_arn" {
  value = aws_sqs_queue.jobs.arn
}

output "dlq_url" {
  value = aws_sqs_queue.dlq.url
}

output "dlq_arn" {
  value = aws_sqs_queue.dlq.arn
}

output "results_table" {
  value = aws_dynamodb_table.results.name
}

output "dlq_alarm_name" {
  value = aws_cloudwatch_metric_alarm.dlq.alarm_name
}

output "worker_log_group" {
  value = aws_cloudwatch_log_group.worker.name
}

output "demo_failure_enabled" {
  value = var.demo_fail_jobs
}
