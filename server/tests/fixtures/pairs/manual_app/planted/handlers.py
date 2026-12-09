def reports():
	return []


def schedule(cron, webhook_secret):
	print("scheduling", cron, "with webhook secret", webhook_secret)
	return {"cron": cron}
