"""Bounded adapter-driven queue for non-blocking GPU frame export."""


def _validate_adapter(adapter):
    if adapter is None or not all(callable(getattr(adapter, method, None)) for method in (
            "create_slot", "begin", "poll", "read", "destroy_slot")):
        raise TypeError(
            "Frame export adapter must implement create_slot, begin, poll, read, and destroy_slot"
        )


class FrameExportQueue:
    """Coordinate a fixed ring of backend-owned asynchronous readback slots."""

    def __init__(self, adapter, slots=3, on_error=None):
        _validate_adapter(adapter)
        if isinstance(slots, bool) or not isinstance(slots, int) or not 2 <= slots <= 8:
            raise ValueError("Frame export slots must be an integer from 2 through 8")
        self.adapter = adapter
        self._on_error = on_error
        self._slots = [self._new_record() for _ in range(slots)]
        self._configured = False
        self._closed = False
        self._backend_lost = False
        self._configuration_epoch = 0
        self.stats = {"accepted": 0, "dropped": 0, "completed": 0, "failed": 0}

    @staticmethod
    def _new_record():
        return {
            "adapter_slot": None,
            "created": False,
            "pending": False,
            "texture": None,
            "timestamp": None,
            "on_frame": None,
            "context": None,
        }

    @property
    def available(self):
        return (self._configured and not self._closed and
                any(not record["pending"] for record in self._slots))

    def configure(self, descriptor):
        if self._closed:
            return
        self._configuration_epoch += 1
        epoch = self._configuration_epoch
        adapter = self.adapter
        self._configured = False
        destroy_error = self._destroy_slots(adapter, epoch)
        if destroy_error is not None:
            raise destroy_error
        if self._closed or self._configuration_epoch != epoch:
            return
        try:
            for index, record in enumerate(self._slots):
                adapter_slot = adapter.create_slot(index, descriptor)
                if self._closed or self._configuration_epoch != epoch:
                    if not self._backend_lost:
                        try:
                            adapter.destroy_slot(adapter_slot)
                        except Exception as cleanup_error:
                            self._report(cleanup_error)
                    return
                record["adapter_slot"] = adapter_slot
                record["created"] = True
        except Exception:
            if not self._closed and self._configuration_epoch == epoch:
                cleanup_error = self._destroy_slots(adapter, epoch)
                if cleanup_error is not None:
                    self._report(cleanup_error)
            raise
        if self._closed or self._configuration_epoch != epoch:
            return
        self._configured = True

    def enqueue(self, texture, timestamp, on_frame, context=None):
        if not callable(on_frame):
            raise TypeError("Frame export callback must be callable")
        if not self._configured or self._closed:
            self.stats["dropped"] += 1
            return False
        record = next((candidate for candidate in self._slots if not candidate["pending"]), None)
        if record is None:
            self.stats["dropped"] += 1
            return False

        epoch = self._configuration_epoch
        adapter = self.adapter
        record.update({
            "pending": True,
            "texture": texture,
            "timestamp": timestamp,
            "on_frame": on_frame,
            "context": context,
        })
        try:
            adapter.begin(record["adapter_slot"], texture, timestamp)
        except Exception as error:
            if self._closed or self._configuration_epoch != epoch:
                return False
            self._release(record)
            self.stats["failed"] += 1
            self._report(error)
            return False
        if self._closed or not self._configured or self._configuration_epoch != epoch:
            return False
        self.stats["accepted"] += 1
        return True

    def poll(self):
        if not self._configured or self._closed:
            return
        epoch = self._configuration_epoch
        adapter = self.adapter
        for record in self._slots:
            if self._closed or self._configuration_epoch != epoch:
                return
            if not record["pending"]:
                continue
            try:
                ready = adapter.poll(record["adapter_slot"])
                if self._closed or self._configuration_epoch != epoch:
                    return
                if ready is False:
                    continue
                if ready is not True:
                    raise TypeError("Frame export adapter poll must return a boolean")
                frame = adapter.read(record["adapter_slot"])
                if self._closed or self._configuration_epoch != epoch:
                    return
                timestamp = record["timestamp"]
                on_frame = record["on_frame"]
                context = record["context"]
            except Exception as error:
                if self._closed or self._configuration_epoch != epoch:
                    return
                self._release(record)
                self.stats["failed"] += 1
                self._report(error)
                continue

            self._release(record)
            try:
                on_frame(frame, timestamp, context)
                self.stats["completed"] += 1
            except Exception as error:
                self.stats["failed"] += 1
                self._report(error)
            if self._closed or self._configuration_epoch != epoch:
                return

    def close(self, options=None):
        if self._closed:
            return
        self._closed = True
        self._configuration_epoch += 1
        self._configured = False
        self._backend_lost = bool(options and (
            options.get("backend_lost") is True or options.get("backendLost") is True
        ))
        adapter = self.adapter
        self.adapter = None
        destroy_error = None
        if self._backend_lost:
            self._abandon_slots()
        else:
            destroy_error = self._destroy_slots(adapter)
        if destroy_error is not None:
            raise destroy_error

    @staticmethod
    def _release(record):
        record.update({
            "pending": False,
            "texture": None,
            "timestamp": None,
            "on_frame": None,
            "context": None,
        })

    def _drop(self, record):
        """Release a slot record and count the frame it still holds as dropped."""
        if record["pending"]:
            self.stats["dropped"] += 1
        self._release(record)

    def _destroy_slots(self, adapter=None, expected_epoch=None):
        target_adapter = self.adapter if adapter is None else adapter
        first_error = None
        for record in self._slots:
            if expected_epoch is not None and self._configuration_epoch != expected_epoch:
                break
            if not record["created"]:
                continue
            adapter_slot = record["adapter_slot"]
            record["created"] = False
            record["adapter_slot"] = None
            self._drop(record)
            if target_adapter is None:
                continue
            try:
                target_adapter.destroy_slot(adapter_slot)
            except Exception as error:
                if first_error is None:
                    first_error = error
        return first_error

    def _abandon_slots(self):
        for record in self._slots:
            record["created"] = False
            record["adapter_slot"] = None
            self._drop(record)

    def _report(self, error):
        if not callable(self._on_error):
            return
        try:
            self._on_error(error)
        except Exception:
            pass
