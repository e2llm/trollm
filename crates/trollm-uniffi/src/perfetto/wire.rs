//! Stable fields from Perfetto's Trace, TracePacket, TrackDescriptor and
//! TrackEvent protos. Absolute timestamps and inline names need no intern table.

use std::collections::VecDeque;
use std::io::{self, Write};

const BOOTTIME: u64 = 6;

#[derive(Default)]
struct Message(Vec<u8>);

impl Message {
    fn varint(&mut self, mut value: u64) {
        while value >= 128 {
            self.0.push((value as u8) | 0x80);
            value >>= 7;
        }
        self.0.push(value as u8);
    }

    fn uint(&mut self, field: u64, value: u64) {
        self.varint(field << 3);
        self.varint(value);
    }

    fn fixed64(&mut self, field: u64, value: u64) {
        self.varint(field << 3 | 1);
        self.0.extend_from_slice(&value.to_le_bytes());
    }

    fn bytes(&mut self, field: u64, value: &[u8]) {
        self.varint(field << 3 | 2);
        self.varint(value.len() as u64);
        self.0.extend_from_slice(value);
    }
}

pub(super) enum Type {
    Begin = 1,
    End = 2,
    Instant = 3,
    Counter = 4,
}

pub(super) struct Event {
    body: Message,
    anchor: Option<u64>,
    parent: Option<u64>,
}

impl Event {
    pub(super) fn new(track: u64, kind: Type, name: &str) -> Self {
        let mut body = Message::default();
        body.uint(9, kind as u64);
        body.uint(11, track);
        if !name.is_empty() {
            body.bytes(23, name.as_bytes());
        }
        Self {
            body,
            anchor: None,
            parent: None,
        }
    }

    pub(super) fn counter(track: u64, value: f64) -> Self {
        let mut event = Self::new(track, Type::Counter, "");
        event.body.fixed64(44, value.to_bits());
        event
    }

    pub(super) fn link(&mut self, anchor: Option<u64>, parent: Option<u64>) {
        self.anchor = anchor;
        self.parent = parent;
    }

    fn annotation(&mut self, name: &str, write: impl FnOnce(&mut Message)) {
        let mut annotation = Message::default();
        annotation.bytes(10, name.as_bytes());
        write(&mut annotation);
        self.body.bytes(4, &annotation.0);
    }

    pub(super) fn text(&mut self, name: &str, value: &str) {
        self.annotation(name, |arg| arg.bytes(6, value.as_bytes()));
    }

    pub(super) fn number(&mut self, name: &str, value: u64) {
        self.annotation(name, |arg| arg.uint(3, value));
    }

    pub(super) fn flag(&mut self, name: &str, value: bool) {
        self.annotation(name, |arg| arg.uint(2, u64::from(value)));
    }
}

pub(super) struct Trace<'a> {
    preview: bool,
    output: &'a mut dyn Write,
    tracks: u64,
    pending: VecDeque<(u64, Event)>,
    next_flow: u64,
}

impl<'a> Trace<'a> {
    pub(super) fn new(output: &'a mut dyn Write, preview: bool) -> Self {
        Self {
            output,
            preview,
            tracks: 0,
            pending: VecDeque::new(),
            next_flow: 1,
        }
    }

    fn packet(&mut self, packet: Message) -> io::Result<()> {
        let mut record = Message::default();
        record.bytes(1, &packet.0);
        self.output.write_all(&record.0)
    }

    pub(super) fn track(
        &mut self,
        name: &str,
        parent: Option<u64>,
        unit: Option<&str>,
    ) -> io::Result<u64> {
        self.tracks += 1;
        if self.preview {
            return Ok(self.tracks);
        }
        let mut descriptor = Message::default();
        descriptor.uint(1, self.tracks);
        descriptor.bytes(2, name.as_bytes());
        if let Some(parent) = parent {
            descriptor.uint(5, parent);
        }
        if let Some(unit) = unit {
            let mut counter = Message::default();
            counter.bytes(6, unit.as_bytes());
            descriptor.bytes(8, &counter.0);
        }
        let mut packet = Message::default();
        packet.bytes(60, &descriptor.0);
        self.packet(packet)?;
        Ok(self.tracks)
    }

    pub(super) fn clock_snapshot(&mut self, boot_ns: u64, real_ns: u64) -> io::Result<()> {
        if self.preview {
            return Ok(());
        }
        const REALTIME: u64 = 1;
        let mut snapshot = Message::default();
        for (id, timestamp) in [(BOOTTIME, boot_ns), (REALTIME, real_ns)] {
            let mut clock = Message::default();
            clock.uint(1, id);
            clock.uint(2, timestamp);
            snapshot.bytes(1, &clock.0);
        }
        snapshot.uint(2, BOOTTIME);
        let mut packet = Message::default();
        packet.bytes(6, &snapshot.0);
        self.packet(packet)
    }

    pub(super) fn event(&mut self, timestamp_ns: u64, mut event: Event) -> io::Result<()> {
        if self.preview {
            return Ok(());
        }
        // Attach a separate flow ID for each causal edge, never a chain
        // through siblings. A small look-ahead permits adding IDs to earlier
        // begin or end records while streaming. The parentId annotation is
        // retained even when the originating packet has already been written.
        if let Some(parent) = event.parent {
            if let Some((_, origin)) = self
                .pending
                .iter_mut()
                .rev()
                .find(|(time, packet)| packet.anchor == Some(parent) && *time <= timestamp_ns)
            {
                origin.body.fixed64(47, self.next_flow);
                event.body.fixed64(48, self.next_flow);
                self.next_flow += 1;
            }
        }
        self.pending.push_back((timestamp_ns, event));
        if self.pending.len() > 256 {
            self.write_first()?;
        }
        Ok(())
    }

    pub(super) fn finish_worker(&mut self) -> io::Result<()> {
        // Span identities can repeat on a cold resume.
        while !self.pending.is_empty() {
            self.write_first()?;
        }
        Ok(())
    }

    fn write_first(&mut self) -> io::Result<()> {
        let (timestamp_ns, event) = self.pending.pop_front().expect("pending event");
        let mut packet = Message::default();
        packet.uint(8, timestamp_ns);
        packet.uint(10, 1); // trusted_packet_sequence_id
        packet.uint(58, BOOTTIME);
        packet.bytes(11, &event.body.0);
        self.packet(packet)
    }
}
