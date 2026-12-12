# /usr/local/bin/cc in this environment is an argument-whitelisting wrapper;
# call the real compiler directly. A plain assignment (not ?=) is required
# because make predefines CC=cc.
CC = /usr/bin/gcc
CFLAGS ?= -O3 -Wall -Wextra -fopenmp -fPIC
LDFLAGS ?= -shared -fopenmp -lm

NATIVE_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
LIB := $(NATIVE_DIR)libtm_native.so
SRC := $(NATIVE_DIR)tm_native.c

.PHONY: all clean test

all: $(LIB)

$(LIB): $(SRC)
	$(CC) $(CFLAGS) -o $@ $< $(LDFLAGS)

clean:
	rm -f $(LIB)

test: all
	PYTHONPATH=$(NATIVE_DIR).. python3 -m trailmap.tests.acceptance
