from apps.coordinator.engine.leases import LeaseQueue

if __name__ == "__main__":
    q = LeaseQueue(["tile-1"])
    a = q.claim("phone", now=0, ttl=5)
    b = q.claim("laptop", now=6)
    print("Expired phone lease reassigned:", a.task_id == b.task_id)
    print("Late phone commit accepted:", q.commit(a, now=7))
    print("Laptop commit accepted:", q.commit(b, now=7))
    print("Simulated time; no distributed benchmark.")
