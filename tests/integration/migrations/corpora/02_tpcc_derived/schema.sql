-- Schema derived from the TPC-C specification (clause 1.3); not a TPC kit.
CREATE TABLE warehouse (
    w_id smallint NOT NULL,
    w_name varchar(10),
    w_street_1 varchar(20),
    w_street_2 varchar(20),
    w_city varchar(20),
    w_state char(2),
    w_zip char(9),
    w_tax numeric(4, 4),
    w_ytd numeric(12, 2),
    PRIMARY KEY (w_id)
);

CREATE TABLE district (
    d_id smallint NOT NULL,
    d_w_id smallint NOT NULL REFERENCES warehouse(w_id),
    d_name varchar(10),
    d_street_1 varchar(20),
    d_street_2 varchar(20),
    d_city varchar(20),
    d_state char(2),
    d_zip char(9),
    d_tax numeric(4, 4),
    d_ytd numeric(12, 2),
    d_next_o_id integer,
    PRIMARY KEY (d_w_id, d_id)
);

CREATE TABLE customer (
    c_id integer NOT NULL,
    c_d_id smallint NOT NULL,
    c_w_id smallint NOT NULL,
    c_first varchar(16),
    c_middle char(2),
    c_last varchar(16),
    c_street_1 varchar(20),
    c_street_2 varchar(20),
    c_city varchar(20),
    c_state char(2),
    c_zip char(9),
    c_phone char(16),
    c_since timestamp without time zone,
    c_credit char(2),
    c_credit_lim numeric(12, 2),
    c_discount numeric(4, 4),
    c_balance numeric(12, 2),
    c_ytd_payment numeric(12, 2),
    c_payment_cnt smallint,
    c_delivery_cnt smallint,
    c_data varchar(500),
    PRIMARY KEY (c_w_id, c_d_id, c_id),
    FOREIGN KEY (c_w_id, c_d_id) REFERENCES district(d_w_id, d_id)
);
CREATE INDEX customer_last_name ON customer (c_w_id, c_d_id, c_last, c_first);

CREATE TABLE history (
    h_c_id integer,
    h_c_d_id smallint,
    h_c_w_id smallint,
    h_d_id smallint,
    h_w_id smallint,
    h_date timestamp without time zone,
    h_amount numeric(6, 2),
    h_data varchar(24),
    FOREIGN KEY (h_c_w_id, h_c_d_id, h_c_id) REFERENCES customer(c_w_id, c_d_id, c_id),
    FOREIGN KEY (h_w_id, h_d_id) REFERENCES district(d_w_id, d_id)
);

CREATE TABLE orders (
    o_id integer NOT NULL,
    o_d_id smallint NOT NULL,
    o_w_id smallint NOT NULL,
    o_c_id integer,
    o_entry_d timestamp without time zone,
    o_carrier_id smallint,
    o_ol_cnt smallint,
    o_all_local smallint,
    PRIMARY KEY (o_w_id, o_d_id, o_id),
    FOREIGN KEY (o_w_id, o_d_id, o_c_id) REFERENCES customer(c_w_id, c_d_id, c_id)
);

CREATE TABLE new_order (
    no_o_id integer NOT NULL,
    no_d_id smallint NOT NULL,
    no_w_id smallint NOT NULL,
    PRIMARY KEY (no_w_id, no_d_id, no_o_id),
    FOREIGN KEY (no_w_id, no_d_id, no_o_id) REFERENCES orders(o_w_id, o_d_id, o_id)
);

CREATE TABLE item (
    i_id integer NOT NULL,
    i_im_id integer,
    i_name varchar(24),
    i_price numeric(5, 2),
    i_data varchar(50),
    PRIMARY KEY (i_id)
);

CREATE TABLE stock (
    s_i_id integer NOT NULL REFERENCES item(i_id),
    s_w_id smallint NOT NULL REFERENCES warehouse(w_id),
    s_quantity smallint,
    s_dist_01 char(24),
    s_dist_02 char(24),
    s_dist_03 char(24),
    s_dist_04 char(24),
    s_dist_05 char(24),
    s_dist_06 char(24),
    s_dist_07 char(24),
    s_dist_08 char(24),
    s_dist_09 char(24),
    s_dist_10 char(24),
    s_ytd numeric(8, 0),
    s_order_cnt smallint,
    s_remote_cnt smallint,
    s_data varchar(50),
    PRIMARY KEY (s_w_id, s_i_id)
);

CREATE TABLE order_line (
    ol_o_id integer NOT NULL,
    ol_d_id smallint NOT NULL,
    ol_w_id smallint NOT NULL,
    ol_number smallint NOT NULL,
    ol_i_id integer,
    ol_supply_w_id smallint,
    ol_delivery_d timestamp without time zone,
    ol_quantity smallint,
    ol_amount numeric(6, 2),
    ol_dist_info char(24),
    PRIMARY KEY (ol_w_id, ol_d_id, ol_o_id, ol_number),
    FOREIGN KEY (ol_w_id, ol_d_id, ol_o_id) REFERENCES orders(o_w_id, o_d_id, o_id),
    FOREIGN KEY (ol_supply_w_id, ol_i_id) REFERENCES stock(s_w_id, s_i_id)
);
