#!/usr/bin/env bash
# Presigned PUT URL for s3://<bucket>/out/<name>: an instance uploads a log or a screenshot
# with `curl -T file "$url"` (Invoke-WebRequest -Method Put on Windows); fetch it with get.sh <name>.
# Valid 4 hours at most, and no longer than the profile's temporary credentials that sign it.
source "$(dirname "$0")/env.sh"
python3 -c "
import boto3, sys
s3 = boto3.client('s3', region_name=sys.argv[3], endpoint_url=f'https://s3.{sys.argv[3]}.amazonaws.com')
print(s3.generate_presigned_url('put_object', Params={'Bucket': sys.argv[1], 'Key': 'out/' + sys.argv[2]}, ExpiresIn=14400))
" "$BUCKET" "$1" "$AWS_REGION"
