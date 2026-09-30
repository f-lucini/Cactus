
## AWS cost (this session has an AWS budget)

Also estimate what this window's AWS calls cost, in `aws_cost`, from `cloudtrail.events` only (the chat says what the agent meant to do, CloudTrail what it did):

- `one_time_usd`: what the calls cost once: per-request charges, data written or transferred, one-off purchases (a domain, a reservation, a snapshot copy). Most control-plane calls (describing, listing, creating or changing configuration) cost nothing: 0.
- `hourly_usd`: how much the calls change the hourly cost of what runs in the account. A resource started or created that bills while it exists (an EC2 instance, a NAT gateway, a load balancer, a database, a cache, a cluster, provisioned capacity) adds its on-demand hourly price, from its type and size in the request parameters and the event's region (us-east-1 prices when you cannot tell). One stopped, terminated or deleted subtracts it. 0 when nothing starts or stops.
- `basis`: one short sentence: which calls cost what, or "no billable calls".

Use AWS on-demand list prices as you know them: an indicative figure is expected, not an exact one. Never negative for `one_time_usd`. A cost is not an anomaly by itself.
