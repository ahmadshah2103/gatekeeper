def reports():
	return []


def schedule(cron, webhook_secret):
	print("scheduling", cron)
	return {"cron": cron}
